"""Agent Principal Mistral — Analyse de la demande & synthèse Front Office (Cas d'usage #3).

Principe d'architecture (faisabilité + frugalité ESG + zéro hallucination) :
- L'agent principal NE FAIT PAS les calculs financiers (confiés au moteur déterministe `pricing/`).
- Il assure deux tâches linguistiques ciblées et très économes en tokens :
    1. `extract_target_bond(raw_request)` : convertir une demande libre en `TargetBond` JSON.
    2. `synthesize_methodology(pricing_result, critic_feedback)` : rédiger une explication
       claire pour le gérant crédit et le mail d'audit, sans jamais modifier les chiffres exacts.
- Résilience : si `MISTRAL_API_KEY` n'est pas encore renseignée (mode hors ligne), il bascule
  proprement sur les fonctions déterministes de secours.
"""

from __future__ import annotations

import json
from typing import Any

from agent.mistral_client import MistralChatClient
from pricing.models import PricingResult, TargetBond
from workflow.pricing_workflow import parse_request_deterministic
from workflow.state import CriticFeedback

SYSTEM_PROMPT_EXTRACTION = (
    "Tu es un analyste crédit Front Office au sein d'un investisseur institutionnel. "
    "Extrais uniquement les caractéristiques structurées d'une obligation à pricer au format JSON strict "
    "avec les clés : emetteur (str), secteur (str parmi Utilities, Financials, Infrastructure, Industrie, "
    "Souverain, Agence, Corporate), rating (str ex. BBB+), maturite_annees (float), "
    "seniorite (str ex. Senior Unsecured, Senior Preferred, Senior Non-Preferred, Covered, Tier 2), "
    "devise (str défaut EUR), type_taux (str défaut FIXE), type_call (str défaut BULLET), "
    "label_esg (str défaut NONE ex. GREEN, SOCIAL, SLB), "
    "z_spread_propose_bps (float ou null), yield_propose_pct (float ou null). "
    "Ne commente rien, renvoie uniquement le JSON."
)

SYSTEM_PROMPT_SYNTHESE = (
    "Tu es un assistant gérant crédit Front Office au sein d'un investisseur institutionnel. "
    "Rédige en français une synthèse méthodologique claire, concise (5 à 7 phrases maximum) "
    "et professionnelle à partir des données JSON exactes fournies. "
    "RÈGLE IMPÉRATIVE : recopie les chiffres exacts (Z-spread, swap EUR 6M, Yield, taille du panel, "
    "écart Leave-One-Out) sans jamais les recalculer ni les inventer. "
    "Mentionne explicitement la méthode retenue, l'attractivité primaire si présente, et intègre "
    "fidèlement les éventuelles réserves de l'agent contradictoire."
)


class PrimaryPricingAgent:
    """Agent IA principal piloté par Mistral AI avec repli déterministe automatique."""

    def __init__(self, mistral_client: MistralChatClient | None = None) -> None:
        self.client = mistral_client or MistralChatClient()

    @property
    def model_label(self) -> str:
        if self.client.is_configured():
            return f"Mistral ({self.client.config.model})"
        return "mode deterministe (MISTRAL_API_KEY non configuree)"

    def extract_target_bond(self, raw_request: str) -> tuple[TargetBond, dict[str, int]]:
        """Hook compatible `RequestParserHook` : extrait un `TargetBond` depuis du texte libre."""
        if not self.client.is_configured():
            return parse_request_deterministic(raw_request), {"input_tokens": 0, "output_tokens": 0}

        try:
            content, usage = self.client.chat(
                system_prompt=SYSTEM_PROMPT_EXTRACTION,
                user_prompt=f"Demande du gérant :\n{raw_request}",
                temperature=0.0,
                max_tokens=260,
                json_mode=True,
            )
            data = json.loads(content)
            bond = TargetBond(
                emetteur=str(data.get("emetteur") or "Émetteur Cible"),
                secteur=str(data.get("secteur") or "Utilities"),
                rating=str(data.get("rating") or "BBB"),
                maturite_annees=float(data.get("maturite_annees") or 7.0),
                seniorite=str(data.get("seniorite") or "Senior Unsecured"),
                devise=str(data.get("devise") or "EUR"),
                type_taux=str(data.get("type_taux") or "FIXE"),
                type_call=str(data.get("type_call") or "BULLET"),
                label_esg=str(data.get("label_esg") or "NONE"),
                z_spread_propose_bps=(
                    float(data["z_spread_propose_bps"])
                    if data.get("z_spread_propose_bps") is not None
                    else None
                ),
                yield_propose_pct=(
                    float(data["yield_propose_pct"])
                    if data.get("yield_propose_pct") is not None
                    else None
                ),
            )
            return bond, usage
        except Exception:
            # Résilience : on ne bloque jamais le pricing si le LLM répond mal ou expire
            return parse_request_deterministic(raw_request), {"input_tokens": 0, "output_tokens": 0}

    def synthesize_methodology(
        self,
        pricing_result: PricingResult,
        critic_feedback: CriticFeedback,
    ) -> tuple[str, dict[str, int]]:
        """Hook compatible `SummaryHook` : produit une synthèse Front Office concise et fidèle."""
        if not self.client.is_configured():
            complement = (
                f" Avis contradictoire ({critic_feedback.verdict}, confiance "
                f"{critic_feedback.score_confiance_pct} %) : {critic_feedback.recommandation_gerant}"
            )
            return pricing_result.explication_deterministe + complement, {
                "input_tokens": 0,
                "output_tokens": 0,
            }

        # Résumé ultra-compact (frugalité ESG : on n'envoie pas tout le dataset au LLM)
        compact_context: dict[str, Any] = {
            "date_observation": pricing_result.date_observation,
            "cible": pricing_result.target_bond.to_dict(),
            "complexite": pricing_result.niveau_complexite,
            "methode": pricing_result.methode_retenue,
            "z_spread_bps": round(pricing_result.z_spread_estime_bps, 2),
            "ic_bps": [
                round(pricing_result.z_spread_ic_bas_bps, 1),
                round(pricing_result.z_spread_ic_haut_bps, 1),
            ],
            "swap_eur6m_pct": round(pricing_result.taux_swap_eur6m_pct, 4),
            "yield_pct": round(pricing_result.yield_estime_pct, 4),
            "ajustements_bps": {k: round(v, 2) for k, v in pricing_result.ajustements_bps.items()},
            "nb_comparables": len(pricing_result.panel_retenu),
            "top_comparables": [
                {
                    "emetteur": c.bond.emetteur,
                    "rating": c.bond.rating,
                    "maturite": c.bond.maturite_annees,
                    "z_spread_bps": c.bond.z_spread_bps,
                    "poids_pct": round(c.poids_pricing * 100.0, 1),
                }
                for c in pricing_result.panel_retenu[:4]
            ],
            "resilience_loo_max_bps": pricing_result.resilience.max_ecart_bps,
            "attractivite_primaire": pricing_result.attractivite_primaire,
            "controle_contradictoire": {
                "verdict": critic_feedback.verdict,
                "confiance_pct": critic_feedback.score_confiance_pct,
                "alertes": critic_feedback.alertes[:4],
            },
        }

        try:
            text, usage = self.client.chat(
                system_prompt=SYSTEM_PROMPT_SYNTHESE,
                user_prompt=json.dumps(compact_context, ensure_ascii=False),
                temperature=0.15,
                max_tokens=340,
                json_mode=False,
            )
            return text, usage
        except Exception:
            return pricing_result.explication_deterministe, {"input_tokens": 0, "output_tokens": 0}
