"""Fabrique d'assemblage du système agentique complet (Workflow + Agents IA + Audit Mailer).

Permet d'instancier en une seule ligne (dans Streamlit, CLI ou tests) un `PricingWorkflow`
branché sur :
- `MarketDataRepository` (mode 'mock' ou 'postgresql'),
- `PrimaryPricingAgent` (Mistral ou repli déterministe),
- `CriticPricingAgent` (Agent contradictoire Mistral ou repli déterministe),
- `AuditMailer` (envoi vers la boîte d'audit configurée ou simulation locale).
"""

from __future__ import annotations

from agent.audit_mailer import AuditMailer
from agent.critic_agent import CriticPricingAgent
from agent.mistral_client import MistralChatClient, MistralConfig
from agent.primary_agent import PrimaryPricingAgent
from workflow.data_repository import MarketDataRepository
from workflow.pricing_workflow import PricingWorkflow


def build_agentic_workflow(
    data_source_mode: str | None = None,
    use_llm: bool = True,
) -> PricingWorkflow:
    """Construit le workflow complet prêt à l'emploi."""
    repository = MarketDataRepository(mode=data_source_mode)
    mailer = AuditMailer()

    if use_llm:
        mistral_client = MistralChatClient()
        primary = PrimaryPricingAgent(mistral_client=mistral_client)
        critic = CriticPricingAgent(mistral_client=mistral_client)
        return PricingWorkflow(
            repository=repository,
            request_parser_hook=primary.extract_target_bond,
            critic_hook=critic.review_pricing,
            summary_hook=primary.synthesize_methodology,
            audit_mailer_hook=mailer.send,
            llm_model_label=primary.model_label,
        )

    # Mode 100 % déterministe (0 token garanti — idéal pour tests hors ligne ou mode dégradé)
    disabled_client = MistralChatClient(config=MistralConfig(api_key=""))
    critic_det = CriticPricingAgent(mistral_client=disabled_client)
    return PricingWorkflow(
        repository=repository,
        request_parser_hook=None,
        critic_hook=critic_det.review_pricing,
        summary_hook=None,
        audit_mailer_hook=mailer.send,
        llm_model_label="mode deterministe (LLM desactive)",
    )
