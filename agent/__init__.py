"""Module `agent` — Agent principal Mistral, Agent contradictoire, client MCP & Audit Mailer."""

from agent.audit_mailer import AuditMailer, AuditMailerConfig
from agent.critic_agent import CriticPricingAgent
from agent.factory import build_agentic_workflow
from agent.mcp_client import MCPClientConfig, UC3MCPClient
from agent.mistral_client import MistralChatClient, MistralConfig
from agent.primary_agent import PrimaryPricingAgent

__all__ = [
    "AuditMailer",
    "AuditMailerConfig",
    "CriticPricingAgent",
    "MCPClientConfig",
    "MistralChatClient",
    "MistralConfig",
    "PrimaryPricingAgent",
    "UC3MCPClient",
    "build_agentic_workflow",
]
