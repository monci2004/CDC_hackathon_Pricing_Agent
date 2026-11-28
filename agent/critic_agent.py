"""Agent Contradictoire (Superviseur / Challenge indépendant) — Cas d'usage #3.

Rôle clé de gouvernance et de supervision indépendante :
- Adopte un rôle d'auditeur risque crédit indépendant qui CHALLENGE la proposition de pricing :
    * Pertinence et diversité du panel (concentration sur un seul émetteur, écarts de maturité/rating).
    * Gestion des cas atypiques (label ESG, clause de call, absence de courbe propre).
    * Stabilité du résultat (Leave-One-Out) et ampleur des ajustements en bps.
    * Cohérence des obligations écartées (outliers / illiquidité).
- Architecture hybride sécurisée :
    1. Exécute d'abord les contrôles quantitatifs déterministes (qui ne ratent aucune anomalie chiffrée).
    2. Si Mistral est configuré, envoie un digest JSON compact (frugal en tokens) pour enrichir
       l'analyse critique d'un regard métier contradictoire.
    3. Règle de sûreté : l'agent IA peut DURCIR un verdict (ex. VALIDE -> VALIDE_AVEC_RESERVES),
       mais ne peut jamais annuler une alerte quantitative critique (`A_REVOIR`).
"""

from __future__ import annotations

import json
from typing import Any

from agent.mistral_client import MistralChatClient
from pricing.models import PricingResult
from workflow.pricing_workflow import default_deterministic_critic
from workflow.state import CriticFeedback, VerdictContradictoire

VERDICT_SEVERITY: dict[str, int] = {
    "VALIDE": 0,
    "VALIDE_AVEC_RESERVES": 1,
    "A_REVOIR": 2,
}

SYSTEM_PROMPT_CONTRADICTOIRE = (
    "Tu es un auditeur indépendant du département Risques Crédit d'un investisseur institutionnel. "
    "Ton rôle est d'être un AGENT CONTRADICTOIRE rigoureux mais constructif qui challenge une "
    "proposition de pricing obligataire avant décision du gérant. "
    "Examine le dossier JSON fourni : qualité du panel, concentration d'émetteurs, écarts de "
    "maturité/rating, ajustements Call/ESG, stabilité Leave-One-Out et titres écartés. "
    "Réponds UNIQUEMENT en JSON strict avec les clés suivantes :\n"
    "  - verdict : 'VALIDE' | 'VALIDE_AVEC_RESERVES' | 'A_REVOIR'\n"
    "  - score_confiance_pct : entier entre 30 et 98\n"
    "  - alertes_supplementaires : liste de 0 à 3 objections concrètes et chiffrées (en français)\n"
    "  - points_forts : liste de 1 à 2 points positifs vérifiés\n"
    "  - recommandation_gerant : 1 à 2 phrases d'action concrète pour le gérant crédit.\n"
    "N'invente aucun chiffre qui ne figure pas dans le JSON."
)


def _extra_structural_checks(pricing_result: PricingResult) -> list[str]:
    """Vérifications structurelles complémentaires (concentration émetteur, décalage maturité)."""
    extra_alerts: list[str] = []
    panel = pricing_result.panel_retenu
    if not panel:
        return extra_alerts

    # 1. Concentration sur un seul émetteur hors cas SIMPLE
    distinct_issuers = {c.bond.emetteur.upper() for c in panel}
    if pricing_result.niveau_complexite != "SIMPLE" and len(distinct_issuers) <= 2:
        extra_alerts.append(
            f"Faible diversification du panel ({len(distinct_issuers)} émetteur(s) distinct(s)) : "
            "risque de biais idiosyncratique."
        )

    # 2. Poids excessif d'un seul comparable hors cas SIMPLE
    max_weight = max(c.poids_pricing for c in panel)
    if pricing_result.niveau_complexite != "SIMPLE" and max_weight > 0.45:
        dominant = max(panel, key=lambda c: c.poids_pricing)
        extra_alerts.append(
            f"Forte pondération d'un seul comparable ({dominant.bond.emetteur}, "
            f"{dominant.poids_pricing * 100:.0f} % du poids)."
        )

    # 3. Écart pondéré de maturité important (sur les titres ayant réellement un poids)
    total_w = sum(c.poids_pricing for c in panel)
    if total_w > 0:
        weighted_mat_diff = sum(c.poids_pricing * c.ecart_maturite_annees for c in panel) / total_w
    else:
        weighted_mat_diff = sum(c.ecart_maturite_annees for c in panel) / len(panel)
    if weighted_mat_diff > 2.5:
        extra_alerts.append(
            f"Écart pondéré de maturité élevé ({weighted_mat_diff:.1f} ans) entre le panel actif "
            "et la cible : l'estimation dépend davantage de l'hypothèse de pente de maturité."
        )

    # 4. Vérification ciblée des outliers/illiquides écartés dans le MÊME secteur
    target_sector = pricing_result.target_bond.secteur.strip().upper()
    outliers = [
        c for c in pricing_result.obligations_ecartees
        if c.bond.secteur.strip().upper() == target_sector
        and (
            "outlier" in c.motif_selection_exclusion.lower()
            or "illiquid" in c.motif_selection_exclusion.lower()
        )
    ]
    if outliers:
        names = ", ".join(f"{c.bond.emetteur} ({c.bond.z_spread_bps:.0f} bps)" for c in outliers[:2])
        extra_alerts.append(
            f"Vérification d'exclusion sectorielle : {len(outliers)} titre(s) atypique(s)/illiquide(s) "
            f"écarté(s) dans le secteur {pricing_result.target_bond.secteur} ({names}) — "
            "confirmer qu'il ne s'agit pas d'un signal de stress sectoriel."
        )

    return extra_alerts


class CriticPricingAgent:
    """Agent contradictoire indépendant (contrôles quantitatifs + challenge Mistral)."""

    def __init__(self, mistral_client: MistralChatClient | None = None) -> None:
        self.client = mistral_client or MistralChatClient()

    def review_pricing(self, pricing_result: PricingResult) -> tuple[CriticFeedback, dict[str, int]]:
        """Hook compatible `CriticHook` : audite le pricing et renvoie un verdict argumenté."""
        base = default_deterministic_critic(pricing_result)
        for alert in _extra_structural_checks(pricing_result):
            if alert not in base.alertes:
                base.alertes.append(alert)

        # Ajustement prudent si de nouvelles alertes structurelles sont apparues
        if base.verdict == "VALIDE" and len(base.alertes) >= 2:
            base.verdict = "VALIDE_AVEC_RESERVES"
            base.score_confiance_pct = min(base.score_confiance_pct, 85)

        if not self.client.is_configured():
            base.source = "critic_agent_deterministe"
            return base, {"input_tokens": 0, "output_tokens": 0}

        # Digest JSON compact pour limiter les tokens (critère ESG)
        digest: dict[str, Any] = {
            "cible": pricing_result.target_bond.to_dict(),
            "complexite": pricing_result.niveau_complexite,
            "methode": pricing_result.methode_retenue,
            "z_spread_estime_bps": round(pricing_result.z_spread_estime_bps, 2),
            "ic_bps": [
                round(pricing_result.z_spread_ic_bas_bps, 1),
                round(pricing_result.z_spread_ic_haut_bps, 1),
            ],
            "swap_extrapole": pricing_result.swap_extrapole,
            "ajustements_bps": {k: round(v, 2) for k, v in pricing_result.ajustements_bps.items()},
            "resilience_loo_max_bps": pricing_result.resilience.max_ecart_bps,
            "titre_plus_influent": pricing_result.resilience.obligation_la_plus_influente,
            "panel_retenu": [
                {
                    "isin": c.bond.isin,
                    "emetteur": c.bond.emetteur,
                    "secteur": c.bond.secteur,
                    "rating": c.bond.rating,
                    "maturite": c.bond.maturite_annees,
                    "call": c.bond.type_call,
                    "esg": c.bond.label_esg,
                    "z_spread_bps": c.bond.z_spread_bps,
                    "score": round(c.score_similarite, 2),
                    "poids_pct": round(c.poids_pricing * 100.0, 1),
                }
                for c in pricing_result.panel_retenu
            ],
            "alertes_quantitatives_deja_detectees": base.alertes,
        }

        try:
            content, usage = self.client.chat(
                system_prompt=SYSTEM_PROMPT_CONTRADICTOIRE,
                user_prompt=json.dumps(digest, ensure_ascii=False),
                temperature=0.1,
                max_tokens=360,
                json_mode=True,
            )
            llm_data = json.loads(content)

            # Fusion sécurisée : on garde toujours le verdict le plus prudent entre base et LLM
            llm_verdict_raw = str(llm_data.get("verdict", base.verdict)).upper()
            llm_verdict: VerdictContradictoire = (
                llm_verdict_raw
                if llm_verdict_raw in VERDICT_SEVERITY
                else base.verdict
            )
            final_verdict: VerdictContradictoire = (
                llm_verdict
                if VERDICT_SEVERITY[llm_verdict] >= VERDICT_SEVERITY[base.verdict]
                else base.verdict
            )

            merged_alerts = list(base.alertes)
            for a in llm_data.get("alertes_supplementaires") or []:
                a_str = str(a).strip()
                if a_str and a_str not in merged_alerts:
                    merged_alerts.append(a_str)

            merged_strengths = list(base.points_forts)
            for p in llm_data.get("points_forts") or []:
                p_str = str(p).strip()
                if p_str and p_str not in merged_strengths:
                    merged_strengths.append(p_str)

            llm_conf = int(llm_data.get("score_confiance_pct", base.score_confiance_pct))
            final_conf = max(30, min(98, min(base.score_confiance_pct, llm_conf)))
            reco = str(llm_data.get("recommandation_gerant") or base.recommandation_gerant).strip()

            return (
                CriticFeedback(
                    verdict=final_verdict,
                    score_confiance_pct=final_conf,
                    alertes=merged_alerts,
                    points_forts=merged_strengths,
                    recommandation_gerant=reco,
                    source="critic_agent_mistral",
                ),
                usage,
            )
        except Exception:
            base.source = "critic_agent_deterministe"
            return base, {"input_tokens": 0, "output_tokens": 0}
