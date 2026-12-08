"""Orchestration pas à pas du raisonnement de pricing obligataire (Cas d'usage #3).

Enchaînement clair et auditable en 5 étapes :
    1. analyser_requete            : Extraction / validation des caractéristiques de l'obligation cible
    2. charger_donnees_et_panel    : Lecture SQL/Mock/MCP (+ simulation optionnelle de perte d'info)
    3. calculer_pricing            : Moteur financier déterministe (Z-spread, Swap EUR 6M, Yield, LOO)
    4. controler_resultat          : Revue critique (Agent contradictoire Mistral ou règles de secours)
    5. preparer_trace_et_audit     : Synthèse métier, préparation du mail d'audit & persistance SQL

Architecture découplée :
- Fonctionne immédiatement en mode 100 % autonome (déterministe, 0 token).
- Accepte les hooks d'agents IA (`primary_agent`, `critic_agent`, `audit_mailer`)
  qui seront branchés à l'Étape 5 (module `agent/`).
"""

from __future__ import annotations

import re
import time
from typing import Any, Callable

from pricing.models import MarketBond, PricingResult, TargetBond
from pricing.zspread_engine import price_bond
from workflow.data_repository import MarketDataRepository
from workflow.state import CriticFeedback, WorkflowState

# Types des hooks optionnels qui seront fournis par le module `agent/` à l'Étape 5
RequestParserHook = Callable[[str], tuple[TargetBond, dict[str, int]]]
CriticHook = Callable[[PricingResult], tuple[CriticFeedback, dict[str, int]]]
SummaryHook = Callable[[PricingResult, CriticFeedback], tuple[str, dict[str, int]]]
AuditMailerHook = Callable[[dict[str, Any]], tuple[str, dict[str, Any]]]


def parse_request_deterministic(raw_request: str) -> TargetBond:
    """Extracteur déterministe léger (secours si aucun LLM n'est branché).

    Reconnaît les motifs courants dans une demande libre en français :
    rating (ex. BBB+), maturité (ex. 8 ans / 7.5Y), devise (EUR), call, ESG, spread proposé.
    """
    text = raw_request.strip()
    upper = text.upper()

    # Rating (AAA à CCC, avec gestion propre des suffixes '+' et '-')
    m_rating = re.search(
        r"(?<![A-Z0-9])(AAA|AA[+-]?|A[+-]?|BBB[+-]?|BB[+-]?|B[+-]?|CCC[+-]?)(?![A-Z0-9+-])",
        upper,
    )
    rating = m_rating.group(1) if m_rating else "BBB"

    # Maturité (ex. "8 ans", "7.5 ans", "10Y", "7,5 ans")
    m_mat = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ANS?|AN|Y\b|YEARS?)", upper)
    maturite = float(m_mat.group(1).replace(",", ".")) if m_mat else 7.0

    # Secteur
    secteur = "Utilities"
    if any(k in upper for k in ("BANQUE", "BANK", "FINANC", "CREDIT", "ASSUR")):
        secteur = "Financials"
    elif any(k in upper for k in ("INFRA", "RAIL", "AUTOROUTE", "PORT", "HYDRO")):
        secteur = "Infrastructure"
    elif any(k in upper for k in ("INDUSTR", "AUTO", "MOBILIT")):
        secteur = "Industrie"

    # Séniorité
    seniorite = "Senior Unsecured"
    if "TIER 2" in upper or "SUBORD" in upper:
        seniorite = "Tier 2"
    elif "NON-PREFERRED" in upper or "SNP" in upper:
        seniorite = "Senior Non-Preferred"
    elif "PREFERRED" in upper:
        seniorite = "Senior Preferred"
    elif "COVERED" in upper:
        seniorite = "Covered"

    # Call & ESG
    m_call = re.search(r"(CALLABLE_[A-Z0-9]+|\d+NC\d+)", upper)
    type_call = m_call.group(1) if m_call else ("CALLABLE" if "CALL" in upper else "BULLET")
    if re.fullmatch(r"\d+NC\d+", type_call):
        type_call = f"CALLABLE_{type_call}"

    label_esg = "NONE"
    if "GREEN" in upper or "VERT" in upper:
        label_esg = "GREEN"
    elif "SOCIAL" in upper:
        label_esg = "SOCIAL"
    elif "ESG" in upper or "SLB" in upper:
        label_esg = "ESG"

    # Spread primaire proposé (ex. "proposé à 128 bps")
    m_spread = re.search(r"(\d+(?:[.,]\d+)?)\s*BPS", upper)
    z_propose = float(m_spread.group(1).replace(",", ".")) if m_spread else None

    # Émetteur (s'arrête avant un mot-clé métier ou une ponctuation)
    m_em = re.search(
        r"(?:emetteur|émetteur|obligation)\s+(?:de\s+|d')?([A-Za-zÀ-ÿ0-9\- ]+?)"
        r"(?=\s+(?:secteur|rating|not[ée]|maturit|senior|tier|eur\b|propos|callable|green|esg|aaa\b|aa[+-]?|bbb[+-]?|bb[+-]?)|[,.;:()]|$)",
        text,
        flags=re.IGNORECASE,
    )
    emetteur = m_em.group(1).strip(" ,.;:()") if m_em else "Émetteur Cible (à préciser)"

    return TargetBond(
        emetteur=emetteur,
        secteur=secteur,
        rating=rating,
        maturite_annees=maturite,
        seniorite=seniorite,
        devise="EUR",
        type_taux="FIXE",
        type_call=type_call,
        label_esg=label_esg,
        z_spread_propose_bps=z_propose,
    )


def default_deterministic_critic(pricing_result: PricingResult) -> CriticFeedback:
    """Contrôle critique déterministe (socle avant branchement de l'agent Mistral à l'Étape 5).

    Vérifie automatiquement 5 points de vigilance métier :
    1. Taille du panel comparable.
    2. Niveau de complexité et importance des ajustements.
    3. Stabilité Leave-One-Out (perte d'information).
    4. Extrapolation éventuelle sur la courbe swap EUR 6M.
    5. Présence d'outliers écartés (bonne hygiène des données).
    """
    alertes: list[str] = list(pricing_result.avertissements_techniques)
    points_forts: list[str] = []

    nb_comp = len(pricing_result.panel_retenu)
    if nb_comp >= 4:
        points_forts.append(f"Panel solide composé de {nb_comp} obligations comparables.")
    elif nb_comp >= 2:
        alertes.append(f"Panel relativement restreint ({nb_comp} comparables) : surveiller la sensibilité.")
    else:
        alertes.append("Panel critique (< 2 comparables) : estimation fragile nécessitant validation manuelle.")

    if pricing_result.resilience.est_stable:
        points_forts.append(
            f"Résilience validée : écart maximal Leave-One-Out limité à "
            f"{pricing_result.resilience.max_ecart_bps:.1f} bps."
        )
    else:
        alertes.append(
            f"Instabilité détectée au test Leave-One-Out (écart max "
            f"{pricing_result.resilience.max_ecart_bps:.1f} bps)."
        )

    total_abs_adj = sum(abs(v) for v in pricing_result.ajustements_bps.values())
    if total_abs_adj > 20.0:
        alertes.append(
            f"Ajustements cumulés importants ({total_abs_adj:.1f} bps au total) : "
            "les hypothèses d'ajustement doivent être revues par le gérant."
        )
    else:
        points_forts.append("Ajustements de spread mesurés et cohérents avec les comparables.")

    # Verdict synthétique et score de confiance indicatif
    if nb_comp < 2 or not pricing_result.resilience.est_stable:
        verdict = "A_REVOIR"
        confiance = 55
        reco = (
            "Revue manuelle recommandée par le gérant crédit avant engagement sur le marché primaire "
            "(sensibilité élevée ou couverture insuffisante)."
        )
    elif pricing_result.niveau_complexite == "COMPLEXE" or len(alertes) > 0:
        verdict = "VALIDE_AVEC_RESERVES"
        confiance = 76 if pricing_result.niveau_complexite == "COMPLEXE" else 84
        reco = (
            "Valorisation cohérente et exploitable comme référence, en tenant compte de la "
            f"fourchette [{pricing_result.z_spread_ic_bas_bps:.1f} ; "
            f"{pricing_result.z_spread_ic_haut_bps:.1f}] bps et des réserves signalées."
        )
    else:
        verdict = "VALIDE"
        confiance = 93
        reco = (
            "Valorisation robuste et directement exploitable pour la décision d'investissement "
            "sur le marché primaire."
        )

    return CriticFeedback(
        verdict=verdict,
        score_confiance_pct=confiance,
        alertes=alertes,
        points_forts=points_forts,
        recommandation_gerant=reco,
        source="regles_deterministes",
    )


def build_audit_mail_payload(state: WorkflowState) -> dict[str, Any]:
    """Assemble la charge utile structurée du mail d'audit."""
    assert state.target_bond is not None
    assert state.pricing_result is not None
    assert state.critic_feedback is not None

    tb = state.target_bond
    pr = state.pricing_result
    cf = state.critic_feedback
    fg = state.frugality

    subject = (
        f"[Bond Pricing Audit] {tb.emetteur} | {tb.rating} | {tb.maturite_annees:.1f}Y | "
        f"Obs {state.date_observation} | Z={pr.z_spread_estime_bps:.1f} bps"
    )

    lignes_panel = [
        (
            f"  - {c.bond.isin} | {c.bond.emetteur} | {c.bond.rating} | {c.bond.maturite_annees:.1f}Y | "
            f"Z={c.bond.z_spread_bps:.1f} bps -> ajusté {c.z_spread_ajuste_bps:.1f} bps | "
            f"score={c.score_similarite:.2f} | poids={c.poids_pricing * 100:.1f}%"
        )
        for c in pr.panel_retenu
    ]

    lignes_alertes = [f"  - {a}" for a in cf.alertes] or ["  - Aucune alerte critique détectée."]
    lignes_etapes = [
        f"  {ev.step_order}. [{ev.actor}] {ev.step_name} ({ev.status}, {ev.duration_ms} ms) : {ev.message}"
        for ev in state.events
    ]

    corps = "\n".join(
        [
            "=== RAPPORT D'AUDIT — PRICING OBLIGATAIRE PAR COMPARABLES ===",
            f"Run ID            : {state.run_id}",
            f"Date d'observation: {state.date_observation} (source: {state.data_source_mode})",
            "",
            "1. OBLIGATION CIBLE",
            f"   Émetteur : {tb.emetteur} | Secteur : {tb.secteur} | Rating : {tb.rating}",
            f"   Maturité : {tb.maturite_annees:.2f} ans | Séniorité : {tb.seniorite} | Devise : {tb.devise}",
            f"   Structure: {tb.type_taux} | Call : {tb.type_call} | ESG : {tb.label_esg}",
            "",
            "2. RÉSULTATS DE VALORISATION (MOTEUR DÉTERMINISTE)",
            f"   Complexité         : {pr.niveau_complexite}",
            f"   Méthode retenue    : {pr.methode_retenue}",
            f"   Z-spread estimé    : {pr.z_spread_estime_bps:.2f} bps "
            f"(IC [{pr.z_spread_ic_bas_bps:.1f} ; {pr.z_spread_ic_haut_bps:.1f}] bps)",
            f"   Taux Swap EUR 6M   : {pr.taux_swap_eur6m_pct:.4f} %",
            f"   Yield Fair Value   : {pr.yield_estime_pct:.4f} %",
            f"   Ajustements (bps)  : { {k: round(v, 2) for k, v in pr.ajustements_bps.items()} }",
            f"   Résilience LOO max : {pr.resilience.max_ecart_bps:.2f} bps "
            f"(titre le plus influent : {pr.resilience.obligation_la_plus_influente})",
            "",
            "3. PANEL COMPARABLE RETENU",
            *lignes_panel,
            "",
            "4. CONTRÔLE CONTRADICTOIRE",
            f"   Verdict ({cf.source}) : {cf.verdict} (confiance indicative : {cf.score_confiance_pct} %)",
            f"   Recommandation : {cf.recommandation_gerant}",
            "   Alertes / Points d'attention :",
            *lignes_alertes,
            "",
            "5. SYNTHÈSE MÉTHODOLOGIQUE",
            f"   {state.executive_summary}",
            "",
            "6. FRUGALITÉ & TRAÇABILITÉ D'EXÉCUTION",
            f"   Modèle LLM : {fg.llm_modele} | Tokens : {fg.total_tokens} "
            f"(in={fg.llm_tokens_entree}, out={fg.llm_tokens_sortie})",
            f"   Appels MCP : {fg.mcp_appels_nb} | Requêtes SQL : {fg.sql_requetes_nb} | "
            f"Durée : {fg.duree_totale_ms} ms",
            "   Journal des étapes :",
            *lignes_etapes,
        ]
    )

    return {
        "to": "audit@example.com",
        "subject": subject,
        "body_text": corps,
        "run_id": state.run_id,
    }


class PricingWorkflow:
    """Chef d'orchestre du Cas d'usage #3 (5 étapes séquentielles et traçables)."""

    def __init__(
        self,
        repository: MarketDataRepository | None = None,
        request_parser_hook: RequestParserHook | None = None,
        critic_hook: CriticHook | None = None,
        summary_hook: SummaryHook | None = None,
        audit_mailer_hook: AuditMailerHook | None = None,
        llm_model_label: str = "aucun (mode deterministe)",
    ) -> None:
        self.repository = repository or MarketDataRepository(mode="mock")
        self.request_parser_hook = request_parser_hook
        self.critic_hook = critic_hook
        self.summary_hook = summary_hook
        self.audit_mailer_hook = audit_mailer_hook
        self.llm_model_label = llm_model_label

    def run(
        self,
        date_observation: str,
        target_bond: TargetBond | None = None,
        raw_request: str = "",
        excluded_isins_for_resilience_test: list[str] | None = None,
        send_audit_mail: bool = False,
        persist_to_db: bool = True,
    ) -> WorkflowState:
        """Exécute le workflow complet de bout en bout pour une date d'observation."""
        t_start_global = time.perf_counter()
        state = WorkflowState(
            date_observation=date_observation,
            data_source_mode=self.repository.mode,
            raw_request=raw_request,
        )
        state.frugality.llm_modele = self.llm_model_label

        # ------------------------------------------------------------------
        # ÉTAPE 1 : Analyse & structuration de la demande
        # ------------------------------------------------------------------
        t0 = time.perf_counter()
        if target_bond is not None:
            state.target_bond = target_bond
            state.add_event(
                step_name="01_analyser_requete",
                actor="workflow",
                status="OK",
                message=(
                    f"Caractéristiques reçues directement pour {target_bond.emetteur} "
                    f"({target_bond.rating}, {target_bond.maturite_annees}Y)."
                ),
                details=target_bond.to_dict(),
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        elif raw_request.strip():
            if self.request_parser_hook is not None:
                parsed, usage = self.request_parser_hook(raw_request)
                state.target_bond = parsed
                state.frugality.llm_tokens_entree += usage.get("input_tokens", 0)
                state.frugality.llm_tokens_sortie += usage.get("output_tokens", 0)
                actor = "primary_agent"
            else:
                state.target_bond = parse_request_deterministic(raw_request)
                actor = "workflow"
            state.add_event(
                step_name="01_analyser_requete",
                actor=actor,
                status="OK",
                message=(
                    f"Demande analysée : {state.target_bond.emetteur} "
                    f"({state.target_bond.secteur}, {state.target_bond.rating}, "
                    f"{state.target_bond.maturite_annees}Y)."
                ),
                details=state.target_bond.to_dict(),
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        else:
            raise ValueError("Il faut fournir soit `target_bond`, soit `raw_request`.")

        # ------------------------------------------------------------------
        # ÉTAPE 2 : Chargement des données de marché (PRICING / Mock)
        # ------------------------------------------------------------------
        t0 = time.perf_counter()
        swap_curve, sql_swap = self.repository.get_swap_curve(date_observation)
        market_bonds, sql_bonds = self.repository.get_market_bonds(
            date_observation=date_observation,
            devise=state.target_bond.devise,
        )
        state.frugality.sql_requetes_nb += sql_swap + sql_bonds
        state.swap_curve = swap_curve

        # Simulation optionnelle d'une perte d'information (démo résilience devant le jury)
        if excluded_isins_for_resilience_test:
            drop_set = {x.upper() for x in excluded_isins_for_resilience_test}
            avant = len(market_bonds)
            market_bonds = [b for b in market_bonds if b.isin.upper() not in drop_set]
            state.simulation_perte_info = {
                "isins_masques": sorted(drop_set),
                "nb_obligations_avant": avant,
                "nb_obligations_apres": len(market_bonds),
            }

        state.nb_obligations_univers = len(market_bonds)
        state.add_event(
            step_name="02_charger_donnees_marche",
            actor="sql" if self.repository.mode == "postgresql" else "workflow",
            status="WARNING" if state.simulation_perte_info else "OK",
            message=(
                f"{len(market_bonds)} obligation(s) et {len(swap_curve)} piliers swap EUR 6M "
                f"chargés pour le {date_observation}."
            ),
            details={
                "source": self.repository.mode,
                "nb_obligations": len(market_bonds),
                "nb_piliers_swap": len(swap_curve),
                "simulation_perte_info": state.simulation_perte_info,
            },
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )

        # ------------------------------------------------------------------
        # ÉTAPE 3 : Constitution du panel & Calcul pricing déterministe
        # ------------------------------------------------------------------
        t0 = time.perf_counter()
        pr = price_bond(
            target=state.target_bond,
            date_observation=date_observation,
            market_bonds=market_bonds,
            swap_curve=swap_curve,
        )
        state.pricing_result = pr
        state.add_event(
            step_name="03_panel_et_calcul_pricing",
            actor="workflow",
            status="WARNING" if pr.avertissements_techniques else "OK",
            message=(
                f"Cas {pr.niveau_complexite} : panel de {len(pr.panel_retenu)} comparable(s), "
                f"Z-spread = {pr.z_spread_estime_bps:.1f} bps, "
                f"Swap EUR 6M = {pr.taux_swap_eur6m_pct:.3f} %, "
                f"Yield = {pr.yield_estime_pct:.3f} %."
            ),
            details={
                "niveau_complexite": pr.niveau_complexite,
                "nb_comparables_retenus": len(pr.panel_retenu),
                "nb_obligations_ecartees": len(pr.obligations_ecartees),
                "z_spread_estime_bps": round(pr.z_spread_estime_bps, 2),
                "yield_estime_pct": round(pr.yield_estime_pct, 4),
                "loo_max_ecart_bps": round(pr.resilience.max_ecart_bps, 2),
            },
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )

        # ------------------------------------------------------------------
        # ÉTAPE 4 : Contrôle critique (Agent contradictoire / règles)
        # ------------------------------------------------------------------
        t0 = time.perf_counter()
        if self.critic_hook is not None:
            feedback, usage = self.critic_hook(pr)
            state.critic_feedback = feedback
            state.frugality.llm_tokens_entree += usage.get("input_tokens", 0)
            state.frugality.llm_tokens_sortie += usage.get("output_tokens", 0)
            critic_actor = "critic_agent"
        else:
            state.critic_feedback = default_deterministic_critic(pr)
            critic_actor = "workflow"

        state.add_event(
            step_name="04_controle_contradictoire",
            actor=critic_actor,
            status="OK" if state.critic_feedback.verdict == "VALIDE" else "WARNING",
            message=(
                f"Verdict {state.critic_feedback.verdict} "
                f"(confiance {state.critic_feedback.score_confiance_pct} %, "
                f"{len(state.critic_feedback.alertes)} alerte(s))."
            ),
            details=state.critic_feedback.to_dict(),
            duration_ms=int((time.perf_counter() - t0) * 1000),
        )

        # ------------------------------------------------------------------
        # ÉTAPE 5 : Synthèse métier, préparation trace d'audit & persistance
        # ------------------------------------------------------------------
        t0 = time.perf_counter()
        if self.summary_hook is not None:
            summary, usage = self.summary_hook(pr, state.critic_feedback)
            state.executive_summary = summary
            state.frugality.llm_tokens_entree += usage.get("input_tokens", 0)
            state.frugality.llm_tokens_sortie += usage.get("output_tokens", 0)
        else:
            state.executive_summary = pr.explication_deterministe

        state.frugality.duree_totale_ms = int((time.perf_counter() - t_start_global) * 1000)
        state.audit_mail_payload = build_audit_mail_payload(state)
        state.audit_mail_statut = "PRET"

        # Envoi optionnel du mail d'audit (via agent/audit_mailer.py à l'Étape 5)
        if send_audit_mail and self.audit_mailer_hook is not None:
            mail_status, mail_info = self.audit_mailer_hook(state.audit_mail_payload)
            state.audit_mail_statut = mail_status
            state.add_event(
                step_name="05_envoi_mail_audit",
                actor="mailer",
                status="OK" if mail_status in ("ENVOYE", "SIMULE") else "ERROR",
                message=f"Trace d'audit vers la boîte d'audit : statut = {mail_status}.",
                details=mail_info,
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )
        else:
            state.add_event(
                step_name="05_preparer_trace_audit",
                actor="workflow",
                status="OK",
                message=(
                    "Rapport d'audit prêt pour l'expédition "
                    f"(statut={state.audit_mail_statut})."
                ),
                details={"subject": state.audit_mail_payload["subject"]},
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )

        if persist_to_db:
            state.db_persisted = self.repository.save_workflow_state(state)

        state.frugality.duree_totale_ms = int((time.perf_counter() - t_start_global) * 1000)
        return state

    def run_two_dates_comparison(
        self,
        target_bond: TargetBond | None = None,
        raw_request: str = "",
        dates: list[str] | None = None,
        send_audit_mail: bool = False,
    ) -> dict[str, Any]:
        """Exécute le workflow sur les deux dates d'observation et calcule l'évolution entre les deux."""
        obs_dates = dates or self.repository.get_observation_dates()
        if not obs_dates:
            raise ValueError("Aucune date d'observation disponible dans la source de données.")

        states: list[WorkflowState] = []
        parsed_bond = target_bond
        for d in obs_dates:
            st = self.run(
                date_observation=d,
                target_bond=parsed_bond,
                raw_request="" if parsed_bond is not None else raw_request,
                send_audit_mail=send_audit_mail,
            )
            # Frugalité : on réutilise la demande structurée déjà extraite pour la 2e date (0 token redondant)
            if parsed_bond is None and st.target_bond is not None:
                parsed_bond = st.target_bond
            states.append(st)

        comparaison: dict[str, Any] = {
            "dates": obs_dates,
            "runs": states,
            "delta": None,
        }
        if len(states) >= 2 and states[0].pricing_result and states[1].pricing_result:
            r1 = states[0].pricing_result
            r2 = states[1].pricing_result
            comparaison["delta"] = {
                "date_1": states[0].date_observation,
                "date_2": states[1].date_observation,
                "delta_z_spread_bps": round(r2.z_spread_estime_bps - r1.z_spread_estime_bps, 2),
                "delta_swap_eur6m_bps": round((r2.taux_swap_eur6m_pct - r1.taux_swap_eur6m_pct) * 100.0, 2),
                "delta_yield_bps": round((r2.yield_estime_pct - r1.yield_estime_pct) * 100.0, 2),
            }
        return comparaison
