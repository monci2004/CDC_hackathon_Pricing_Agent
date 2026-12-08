"""Accès unifié aux données de marché (Mock / PostgreSQL) et persistance d'audit (`app_audit`).

Architecture découplée :
- Mode `mock` (par défaut hors ligne) : lit les données synthétiques de `pricing/mock_data.py`.
- Mode `postgresql` : interroge un schéma relationnel générique (`market_bonds`, `swap_curve`)
  avec découverte dynamique des dates d'observation et cache mémoire par date.
- Persiste les exécutions, panels et journaux d'audit dans le schéma `app_audit`.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from typing import Any

from pricing.mock_data import (
    get_mock_market_bonds,
    get_mock_observation_dates,
    get_mock_swap_curve,
)
from pricing.models import MarketBond, SwapCurvePoint
from workflow.state import WorkflowState


def _validate_identifier(name: str) -> str:
    """Sécurise un identifiant SQL (schéma/table/colonne)."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ValueError(f"Identifiant SQL invalide : {name!r}")
    return name


@dataclass
class SchemaMapping:
    """Mapping configurable des schémas et tables PostgreSQL (surchargeable via `.env`)."""

    pricing_schema: str = os.getenv("PRICING_SCHEMA", "pricing")
    data_app_schema: str = os.getenv("DATA_APP_SCHEMA", "app_audit")
    table_market_bonds: str = os.getenv("TABLE_MARKET_BONDS", "market_bonds")
    table_swap_curve: str = os.getenv("TABLE_SWAP_CURVE", "swap_curve")


# Alias rétrocompatible
ProvisionalSchemaMapping = SchemaMapping


class MarketDataRepository:
    """Connecteur de données avec découverte dynamique des dates et cache mémoire."""

    def __init__(
        self,
        mode: str | None = None,
        schema_mapping: SchemaMapping | None = None,
    ) -> None:
        self.mode = (mode or os.getenv("DATA_SOURCE_MODE", "mock")).strip().lower()
        self.mapping = schema_mapping or SchemaMapping()
        self._cache_bonds: dict[tuple[str, str], list[MarketBond]] = {}
        self._cache_swaps: dict[str, list[SwapCurvePoint]] = {}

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
        if password and not (password.startswith("<") and password.endswith(">")):
            kwargs["password"] = password
        return psycopg2.connect(**kwargs)

    def clear_cache(self) -> None:
        """Vide les caches mémoire (utile lors d'un rafraîchissement des données)."""
        self._cache_bonds.clear()
        self._cache_swaps.clear()

    def get_observation_dates(self) -> list[str]:
        """Découvre dynamiquement les dates d'observation disponibles."""
        if self.mode == "mock":
            return get_mock_observation_dates()

        schema = _validate_identifier(self.mapping.pricing_schema)
        table = _validate_identifier(self.mapping.table_market_bonds)
        query = (
            f"SELECT DISTINCT as_of_date::text "
            f"FROM {schema}.{table} "
            f"ORDER BY 1 ASC;"
        )
        with self._connect_pg() as conn, conn.cursor() as cur:
            cur.execute(query)
            return [str(row[0]) for row in cur.fetchall()]

    def get_swap_curve(self, date_observation: str) -> tuple[list[SwapCurvePoint], int]:
        """Retourne la courbe swap EUR 6M pour une date et le nombre de requêtes SQL exécutées."""
        if date_observation in self._cache_swaps:
            return list(self._cache_swaps[date_observation]), 0

        if self.mode == "mock":
            curve = get_mock_swap_curve(date_observation)
            self._cache_swaps[date_observation] = curve
            return list(curve), 0

        schema = _validate_identifier(self.mapping.pricing_schema)
        table = _validate_identifier(self.mapping.table_swap_curve)
        query = (
            f"SELECT as_of_date::text, tenor_years, swap_rate_pct "
            f"FROM {schema}.{table} "
            f"WHERE as_of_date = %(date_observation)s AND swap_rate_pct IS NOT NULL "
            f"ORDER BY tenor_years ASC;"
        )
        with self._connect_pg() as conn, conn.cursor() as cur:
            cur.execute(query, {"date_observation": date_observation})
            curve = [
                SwapCurvePoint(
                    date_observation=str(r[0]),
                    maturite_annees=float(r[1]),
                    taux_swap_pct=float(r[2]),
                )
                for r in cur.fetchall()
            ]
        self._cache_swaps[date_observation] = curve
        return list(curve), 1

    def get_market_bonds(
        self,
        date_observation: str,
        devise: str = "EUR",
    ) -> tuple[list[MarketBond], int]:
        """Extrait l'univers des obligations secondaires pour une date et une devise données."""
        cache_key = (date_observation, devise.upper())
        if cache_key in self._cache_bonds:
            return list(self._cache_bonds[cache_key]), 0

        if self.mode == "mock":
            bonds = get_mock_market_bonds(date_observation)
            self._cache_bonds[cache_key] = bonds
            return list(bonds), 0

        schema = _validate_identifier(self.mapping.pricing_schema)
        table = _validate_identifier(self.mapping.table_market_bonds)
        query = f"""
            SELECT
                isin,
                as_of_date::text,
                issuer,
                sector,
                rating,
                seniority,
                currency,
                maturity_years,
                z_spread_bps,
                yield_pct,
                coupon_pct,
                coupon_type,
                call_type,
                esg_label,
                bid_ask_spread_bps
            FROM {schema}.{table}
            WHERE as_of_date = %(date_observation)s
              AND UPPER(TRIM(currency)) = UPPER(%(devise)s)
              AND z_spread_bps IS NOT NULL;
        """

        bonds: list[MarketBond] = []
        with self._connect_pg() as conn, conn.cursor() as cur:
            cur.execute(query, {"date_observation": date_observation, "devise": devise})
            for r in cur.fetchall():
                bonds.append(
                    MarketBond(
                        isin=str(r[0]),
                        date_observation=str(r[1]),
                        emetteur=str(r[2]),
                        secteur=str(r[3] or "Corporate"),
                        rating=str(r[4] or "BBB"),
                        seniorite=str(r[5] or "Senior Unsecured"),
                        devise=str(r[6] or devise.upper()),
                        maturite_annees=float(r[7]),
                        z_spread_bps=float(r[8]),
                        yield_pct=float(r[9]) if r[9] is not None else None,
                        coupon_pct=float(r[10]) if r[10] is not None else None,
                        type_taux=str(r[11] or "FIXED"),
                        type_call=str(r[12] or "BULLET"),
                        label_esg=str(r[13] or "NONE"),
                        bid_ask_spread_bps=float(r[14]) if r[14] is not None else 5.0,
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
