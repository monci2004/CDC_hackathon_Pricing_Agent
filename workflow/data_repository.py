"""Accès unifié aux données de marché (PostgreSQL `pricing` / Mock) et persistance (`app_audit`).

Conçu pour des schémas PostgreSQL obligataires de type institutionnel :
- Schéma lecture seule : `pricing`
    * `pricing.euribor_6m`           : piliers courbe swap EUR 6M (`EUR006M Index`, `EUSA1..60 Curncy`)
                                       et colonnes de taux par date (`data_YYYY_MM_DD`...).
    * `pricing.obligations_YYYYMMDD` : une table par date d'observation découverte dynamiquement.
- Schéma lecture/écriture : `app_audit` (configurable via `DATA_APP_SCHEMA`).
- Mode `mock` inclus pour les tests et démonstrations hors ligne.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from pricing.mock_data import (
    get_mock_market_bonds,
    get_mock_observation_dates,
    get_mock_swap_curve,
)
from pricing.models import MarketBond, SwapCurvePoint
from workflow.state import WorkflowState

# ---------------------------------------------------------------------------
# Utilitaires de parsing robuste (données Bloomberg en varchar + dates JS)
# ---------------------------------------------------------------------------

_NA_VALUES = {"", "#N/A", "#N/A N/A", "N/A", "NA", "NULL", "NONE", "-"}


def _clean_str(raw: Any) -> str:
    if raw is None:
        return ""
    s = str(raw).strip()
    return "" if s.upper() in _NA_VALUES else s


def parse_bloomberg_float(raw: Any) -> float | None:
    """Convertit un champ texte Bloomberg en float (gère `#N/A`, espaces, `%`, virgule)."""
    s = _clean_str(raw)
    if not s:
        return None
    s = s.replace("%", "").replace(" ", "").replace(",", ".")
    try:
        val = float(s)
        return val
    except ValueError:
        return None


_EN_MONTHS: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}


def parse_bloomberg_date(raw: Any) -> date | None:
    """Parse une date Bloomberg exportée au format JS (`Sun Nov 02 2036 00:00:00 GMT...`),
    ISO (`YYYY-MM-DD`) ou français (`DD/MM/YYYY`), indépendamment de la locale OS (FR/EN).
    """
    s = _clean_str(raw)
    if not s:
        return None

    # Format JS : "Sun Nov 02 2036 00:00:00 GMT+0000 (...)" -> indépendant de la locale Linux
    m_js = re.search(r"\b([A-Za-z]{3})\s+(\d{1,2})\s+(\d{4})\b", s)
    if m_js:
        month = _EN_MONTHS.get(m_js.group(1).upper())
        if month is not None:
            try:
                return date(int(m_js.group(3)), month, int(m_js.group(2)))
            except ValueError:
                pass

    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%Y/%m/%d", "%m/%d/%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def parse_euribor_tenor_years(label: str) -> float | None:
    """Convertit un ticker courbe swap EUR 6M Bloomberg en maturité en années.

    Exemples réels :
      - 'EUR006M Index' -> 0.5
      - 'EUSA1 Curncy'  -> 1.0
      - 'EUSA10 Curncy' -> 10.0
      - 'EUSA60 Curncy' -> 60.0
    """
    up = _clean_str(label).upper()
    if not up:
        return None
    m_months = re.search(r"EUR0*(\d+)M\b", up)
    if m_months:
        return int(m_months.group(1)) / 12.0
    m_years = re.search(r"EUSA(\d+)\b", up)
    if m_years:
        return float(int(m_years.group(1)))
    m_generic = re.search(r"(\d+(?:\.\d+)?)\s*Y\b", up)
    if m_generic:
        return float(m_generic.group(1))
    return None


def _extract_date_digits(text: str) -> str:
    """Extrait la séquence YYYYMMDD d'une date ISO, d'un nom de table ou d'une colonne."""
    digits = re.sub(r"\D", "", text)
    m = re.search(r"(20\d{6})", digits)
    return m.group(1) if m else digits


def _digits_to_iso(yyyymmdd: str) -> str:
    if len(yyyymmdd) == 8:
        return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"
    return yyyymmdd


def _parse_esg_label(green_raw: Any, social_raw: Any) -> str:
    is_green = _clean_str(green_raw).lower() in ("true", "t", "1", "yes", "oui", "y")
    is_social = _clean_str(social_raw).lower() in ("true", "t", "1", "yes", "oui", "y")
    if is_green and is_social:
        return "GREEN+SOCIAL"
    if is_green:
        return "GREEN"
    if is_social:
        return "SOCIAL"
    return "NONE"


def _parse_call_structure(typematurit: Any, prochainedatecall: Any) -> str:
    mat_type = _clean_str(typematurit).upper()
    if mat_type in ("", "AT MATURITY", "BULLET"):
        return "BULLET"
    call_dt = parse_bloomberg_date(prochainedatecall)
    if mat_type == "CALLABLE" and call_dt is not None:
        return f"CALLABLE ({call_dt.strftime('%Y-%m')})"
    return mat_type


def _validate_identifier(name: str) -> str:
    """Sécurise un identifiant SQL (schéma/table/colonne) découvert dans information_schema."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"Identifiant SQL invalide : {name!r}")
    return name


@dataclass
class ProvisionalSchemaMapping:
    """Paramètres de schémas PostgreSQL (surchargeables via `.env`)."""

    pricing_schema: str = os.getenv("PRICING_SCHEMA", "pricing")
    data_app_schema: str = os.getenv("DATA_APP_SCHEMA", "app_audit")
    table_courbe_swap: str = os.getenv("TABLE_COURBE_SWAP", "euribor_6m")
    table_obligations_prefix: str = os.getenv("TABLE_OBLIGATIONS_PREFIX", "obligations_")


class MarketDataRepository:
    """Connecteur de données avec découverte dynamique anti-reset et cache par date."""

    def __init__(
        self,
        mode: str | None = None,
        schema_mapping: ProvisionalSchemaMapping | None = None,
    ) -> None:
        self.mode = (mode or os.getenv("DATA_SOURCE_MODE", "mock")).strip().lower()
        self.mapping = schema_mapping or ProvisionalSchemaMapping()
        self._cache_bonds: dict[tuple[str, str], list[MarketBond]] = {}
        self._cache_swaps: dict[str, list[SwapCurvePoint]] = {}
        self._date_to_table: dict[str, str] = {}

    def _connect_pg(self):
        """Ouvre une connexion PostgreSQL à partir des variables d'environnement ou `~/.pgpass`."""
        try:
            import psycopg2  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Le paquet 'psycopg2-binary' n'est pas installé. "
                "Utilisez mode='mock' en local ou installez requirements.txt."
            ) from exc

        host = os.getenv("PG_HOST", "localhost")
        database = os.getenv("PG_DATABASE", "bond_pricing_db")
        user = os.getenv("PG_USER", "pricing_user")
        password = os.getenv("PG_PASSWORD", "").strip()
        port = int(os.getenv("PG_PORT", "5432"))

        kwargs: dict[str, Any] = {
            "host": host,
            "port": port,
            "dbname": database,
            "user": user,
            "connect_timeout": 10,
        }
        # Si PG_PASSWORD est vide ou encore en placeholder <...>, psycopg2 utilise ~/.pgpass
        if password and not (password.startswith("<") and password.endswith(">")):
            kwargs["password"] = password
        return psycopg2.connect(**kwargs)

    def clear_cache(self) -> None:
        """Vide les caches mémoire (indispensable juste après la réinitialisation avant pitch)."""
        self._cache_bonds.clear()
        self._cache_swaps.clear()
        self._date_to_table.clear()

    def _discover_obligation_tables(self) -> dict[str, str]:
        """Découvre dynamiquement toutes les tables `pricing.obligations_YYYYMMDD`."""
        if self._date_to_table:
            return dict(self._date_to_table)

        schema = _validate_identifier(self.mapping.pricing_schema)
        prefix = self.mapping.table_obligations_prefix
        query = (
            "SELECT table_name FROM information_schema.tables "
            "WHERE LOWER(table_schema) = LOWER(%(schema)s) "
            "AND LOWER(table_name) LIKE LOWER(%(pattern)s) "
            "ORDER BY table_name ASC;"
        )
        mapping: dict[str, str] = {}
        with self._connect_pg() as conn, conn.cursor() as cur:
            cur.execute(query, {"schema": schema, "pattern": f"{prefix}%"})
            for (tname,) in cur.fetchall():
                digits = _extract_date_digits(str(tname))
                if len(digits) == 8:
                    mapping[_digits_to_iso(digits)] = str(tname)
        self._date_to_table = mapping
        return dict(mapping)

    def get_observation_dates(self) -> list[str]:
        """Découvre dynamiquement les dates d'observation disponibles (jamais codées en dur)."""
        if self.mode == "mock":
            return get_mock_observation_dates()

        tables_map = self._discover_obligation_tables()
        return sorted(tables_map.keys())

    def get_swap_curve(self, date_observation: str) -> tuple[list[SwapCurvePoint], int]:
        """Lit `pricing.euribor_6m` en associant dynamiquement la colonne correspondant à la date."""
        if date_observation in self._cache_swaps:
            return list(self._cache_swaps[date_observation]), 0

        if self.mode == "mock":
            curve = get_mock_swap_curve(date_observation)
            self._cache_swaps[date_observation] = curve
            return list(curve), 0

        schema = _validate_identifier(self.mapping.pricing_schema)
        swap_table = _validate_identifier(self.mapping.table_courbe_swap)
        target_digits = _extract_date_digits(date_observation)

        # Découvrir les colonnes de euribor_6m dynamiquement (tolère différents séparateurs de date)
        col_query = (
            "SELECT column_name FROM information_schema.columns "
            "WHERE LOWER(table_schema) = LOWER(%(schema)s) "
            "AND LOWER(table_name) = LOWER(%(table)s) "
            "ORDER BY ordinal_position ASC;"
        )
        with self._connect_pg() as conn, conn.cursor() as cur:
            cur.execute(col_query, {"schema": schema, "table": swap_table})
            cols = [str(r[0]) for r in cur.fetchall()]

            if len(cols) < 2:
                raise RuntimeError(f"Colonnes insuffisantes dans {schema}.{swap_table} : {cols}")

            tenor_col = _validate_identifier(cols[0])
            rate_col: str | None = None
            for col in cols[1:]:
                if _extract_date_digits(col) == target_digits:
                    rate_col = _validate_identifier(col)
                    break

            if rate_col is None:
                raise RuntimeError(
                    f"Aucune colonne correspondant à la date {date_observation} ({target_digits}) "
                    f"dans {schema}.{swap_table}. Colonnes trouvées : {cols}"
                )

            cur.execute(f"SELECT {tenor_col}, {rate_col} FROM {schema}.{swap_table};")
            curve: list[SwapCurvePoint] = []
            for label, rate_raw in cur.fetchall():
                tenor = parse_euribor_tenor_years(str(label))
                rate = parse_bloomberg_float(rate_raw)
                if tenor is not None and rate is not None:
                    curve.append(
                        SwapCurvePoint(
                            date_observation=date_observation,
                            maturite_annees=tenor,
                            taux_swap_pct=rate,
                        )
                    )

        curve.sort(key=lambda p: p.maturite_annees)
        self._cache_swaps[date_observation] = curve
        return list(curve), 1

    def get_market_bonds(
        self,
        date_observation: str,
        devise: str = "EUR",
    ) -> tuple[list[MarketBond], int]:
        """Extrait et normalise les obligations Bloomberg depuis `pricing.obligations_YYYYMMDD`."""
        cache_key = (date_observation, devise.upper())
        if cache_key in self._cache_bonds:
            return list(self._cache_bonds[cache_key]), 0

        if self.mode == "mock":
            bonds = get_mock_market_bonds(date_observation)
            self._cache_bonds[cache_key] = bonds
            return list(bonds), 0

        tables_map = self._discover_obligation_tables()
        if date_observation not in tables_map:
            raise ValueError(
                f"Aucune table obligations_* trouvée pour la date {date_observation}. "
                f"Dates disponibles : {sorted(tables_map.keys())}"
            )

        schema = _validate_identifier(self.mapping.pricing_schema)
        table = _validate_identifier(tables_map[date_observation])
        obs_dt = parse_bloomberg_date(date_observation) or date.today()

        query = f"""
            SELECT
                id,
                nomobligation,
                ticker,
                nomsecteur,
                industrieemetteur,
                ratingmoyen,
                rangseniorit_obligation,
                devise,
                datematurit,
                datematurit_pricingobligation,
                typecoupon,
                typematurit,
                prochainedatecall,
                greenbond,
                socialbond,
                niveauzspread,
                rendement,
                durationbid
            FROM {schema}.{table}
            WHERE UPPER(TRIM(devise)) = UPPER(%(devise)s);
        """

        bonds: list[MarketBond] = []
        with self._connect_pg() as conn, conn.cursor() as cur:
            cur.execute(query, {"devise": devise})
            for r in cur.fetchall():
                (
                    bond_id,
                    nom_obl,
                    ticker,
                    nom_secteur,
                    industrie,
                    rating,
                    seniorite,
                    dev,
                    date_mat,
                    date_mat_pricing,
                    type_coupon,
                    type_maturite,
                    prochaine_call,
                    green_bond,
                    social_bond,
                    z_spread_raw,
                    rendement_raw,
                    duration_raw,
                ) = r

                z_spread = parse_bloomberg_float(z_spread_raw)
                if z_spread is None:
                    continue

                # Calcul de la maturité résiduelle en années (préférence : datematurit_pricingobligation)
                mat_dt = parse_bloomberg_date(date_mat_pricing) or parse_bloomberg_date(date_mat)
                if mat_dt is not None:
                    mat_years = (mat_dt - obs_dt).days / 365.25
                else:
                    # Fallback pour perpétuelles (PERP/CALL) : prochaine date de call ou duration
                    call_dt = parse_bloomberg_date(prochaine_call)
                    if call_dt is not None:
                        mat_years = (call_dt - obs_dt).days / 365.25
                    else:
                        dur = parse_bloomberg_float(duration_raw)
                        mat_years = dur if (dur is not None and dur > 0) else -1.0

                if mat_years <= 0.05:
                    continue

                emetteur = _clean_str(ticker) or _clean_str(nom_obl) or "INCONNU"
                secteur = _clean_str(nom_secteur) or _clean_str(industrie) or "Corporate"
                rating_clean = _clean_str(rating) or "BBB"
                seniorite_clean = _clean_str(seniorite) or "Sr Unsecured"
                yield_val = parse_bloomberg_float(rendement_raw)

                bonds.append(
                    MarketBond(
                        isin=_clean_str(bond_id) or _clean_str(nom_obl),
                        date_observation=date_observation,
                        emetteur=emetteur,
                        secteur=secteur,
                        rating=rating_clean,
                        seniorite=seniorite_clean,
                        devise=_clean_str(dev) or devise.upper(),
                        maturite_annees=round(mat_years, 3),
                        z_spread_bps=z_spread,
                        yield_pct=yield_val,
                        coupon_pct=None,
                        type_taux=_clean_str(type_coupon) or "FIXED",
                        type_call=_parse_call_structure(type_maturite, prochaine_call),
                        label_esg=_parse_esg_label(green_bond, social_bond),
                        bid_ask_spread_bps=5.0,  # Non fourni dans pricing.obligations_* -> défaut neutre
                        date_maturite=mat_dt.isoformat() if mat_dt else None,
                    )
                )

        self._cache_bonds[cache_key] = bonds
        return list(bonds), 1

    def save_workflow_state(self, state: WorkflowState) -> bool:
        """Persiste le run, son panel et ses événements d'audit dans le schéma d'audit configuré."""
        if self.mode != "postgresql":
            return False
        if state.target_bond is None or state.pricing_result is None or state.critic_feedback is None:
            return False

        s = _validate_identifier(self.mapping.data_app_schema)
        tb = state.target_bond
        pr = state.pricing_result
        cf = state.critic_feedback
        fg = state.frugality

        insert_run = f"""
            INSERT INTO {s}.pricing_runs (
                run_id, date_observation, data_source_mode, demande_utilisateur_brute,
                emetteur, secteur, rating, seniorite, devise, maturite_annees,
                type_taux, type_call, label_esg, caracteristiques_json,
                niveau_complexite, methode_retenue, nb_comparables_retenus,
                z_spread_estime_bps, z_spread_ic_bas_bps, z_spread_ic_haut_bps,
                taux_swap_eur6m_pct, yield_estime_pct, explication_methodologie,
                verdict_contradictoire, alertes_contradictoires, resilience_max_ecart_bps,
                llm_modele, llm_tokens_entree, llm_tokens_sortie, mcp_appels_nb,
                duree_totale_ms, audit_mail_destinataire, audit_mail_statut
            ) VALUES (
                %(run_id)s, %(date_observation)s, %(data_source_mode)s, %(demande_brute)s,
                %(emetteur)s, %(secteur)s, %(rating)s, %(seniorite)s, %(devise)s, %(maturite_annees)s,
                %(type_taux)s, %(type_call)s, %(label_esg)s, %(caracteristiques_json)s::jsonb,
                %(niveau_complexite)s, %(methode_retenue)s, %(nb_comparables_retenus)s,
                %(z_spread_estime_bps)s, %(z_spread_ic_bas_bps)s, %(z_spread_ic_haut_bps)s,
                %(taux_swap_eur6m_pct)s, %(yield_estime_pct)s, %(explication_methodologie)s,
                %(verdict_contradictoire)s, %(alertes_contradictoires)s::jsonb, %(resilience_max_ecart_bps)s,
                %(llm_modele)s, %(llm_tokens_entree)s, %(llm_tokens_sortie)s, %(mcp_appels_nb)s,
                %(duree_totale_ms)s, %(audit_mail_destinataire)s, %(audit_mail_statut)s
            );
        """

        insert_panel = f"""
            INSERT INTO {s}.pricing_panel_details (
                run_id, isin, emetteur, secteur, rating, seniorite, maturite_annees,
                type_call, label_esg, z_spread_bps, yield_pct, retenue_dans_panel,
                score_similarite, poids_pricing, motif_selection_exclusion
            ) VALUES (
                %(run_id)s, %(isin)s, %(emetteur)s, %(secteur)s, %(rating)s, %(seniorite)s,
                %(maturite_annees)s, %(type_call)s, %(label_esg)s, %(z_spread_bps)s,
                %(yield_pct)s, %(retenue_dans_panel)s, %(score_similarite)s,
                %(poids_pricing)s, %(motif_selection_exclusion)s
            );
        """

        insert_event = f"""
            INSERT INTO {s}.pricing_audit_events (
                run_id, step_order, step_name, actor, status, message, details_json, duration_ms
            ) VALUES (
                %(run_id)s, %(step_order)s, %(step_name)s, %(actor)s, %(status)s,
                %(message)s, %(details_json)s::jsonb, %(duration_ms)s
            );
        """

        with self._connect_pg() as conn, conn.cursor() as cur:
            cur.execute(
                insert_run,
                {
                    "run_id": state.run_id,
                    "date_observation": state.date_observation,
                    "data_source_mode": state.data_source_mode,
                    "demande_brute": state.raw_request,
                    "emetteur": tb.emetteur,
                    "secteur": tb.secteur,
                    "rating": tb.rating,
                    "seniorite": tb.seniorite,
                    "devise": tb.devise,
                    "maturite_annees": tb.maturite_annees,
                    "type_taux": tb.type_taux,
                    "type_call": tb.type_call,
                    "label_esg": tb.label_esg,
                    "caracteristiques_json": json.dumps(tb.to_dict(), ensure_ascii=False),
                    "niveau_complexite": pr.niveau_complexite,
                    "methode_retenue": pr.methode_retenue,
                    "nb_comparables_retenus": len(pr.panel_retenu),
                    "z_spread_estime_bps": round(pr.z_spread_estime_bps, 2),
                    "z_spread_ic_bas_bps": round(pr.z_spread_ic_bas_bps, 2),
                    "z_spread_ic_haut_bps": round(pr.z_spread_ic_haut_bps, 2),
                    "taux_swap_eur6m_pct": round(pr.taux_swap_eur6m_pct, 4),
                    "yield_estime_pct": round(pr.yield_estime_pct, 4),
                    "explication_methodologie": state.executive_summary or pr.explication_deterministe,
                    "verdict_contradictoire": cf.verdict,
                    "alertes_contradictoires": json.dumps(cf.alertes, ensure_ascii=False),
                    "resilience_max_ecart_bps": round(pr.resilience.max_ecart_bps, 2),
                    "llm_modele": fg.llm_modele,
                    "llm_tokens_entree": fg.llm_tokens_entree,
                    "llm_tokens_sortie": fg.llm_tokens_sortie,
                    "mcp_appels_nb": fg.mcp_appels_nb,
                    "duree_totale_ms": fg.duree_totale_ms,
                    "audit_mail_destinataire": os.getenv("AUDIT_MAIL_TO", "audit@example.com"),
                    "audit_mail_statut": state.audit_mail_statut,
                },
            )

            for comp in pr.panel_retenu + pr.obligations_ecartees[:5]:
                cur.execute(
                    insert_panel,
                    {
                        "run_id": state.run_id,
                        "isin": comp.bond.isin,
                        "emetteur": comp.bond.emetteur,
                        "secteur": comp.bond.secteur,
                        "rating": comp.bond.rating,
                        "seniorite": comp.bond.seniorite,
                        "maturite_annees": comp.bond.maturite_annees,
                        "type_call": comp.bond.type_call,
                        "label_esg": comp.bond.label_esg,
                        "z_spread_bps": comp.bond.z_spread_bps,
                        "yield_pct": comp.bond.yield_pct,
                        "retenue_dans_panel": comp.retenue_dans_panel,
                        "score_similarite": round(comp.score_similarite, 4),
                        "poids_pricing": round(comp.poids_pricing, 6),
                        "motif_selection_exclusion": comp.motif_selection_exclusion,
                    },
                )

            for ev in state.events:
                cur.execute(
                    insert_event,
                    {
                        "run_id": state.run_id,
                        "step_order": ev.step_order,
                        "step_name": ev.step_name,
                        "actor": ev.actor,
                        "status": ev.status,
                        "message": ev.message,
                        "details_json": json.dumps(ev.details, ensure_ascii=False),
                        "duration_ms": ev.duration_ms,
                    },
                )
            conn.commit()
        return True
