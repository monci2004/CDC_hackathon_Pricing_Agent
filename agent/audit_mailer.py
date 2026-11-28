"""Envoi de la trace d'audit vers une boîte d'audit configurable via API HTTP.

- Authentification par clé API configurable (en-tête `Ocp-Apim-Subscription-Key`), timeout <= 60 s.
- Mode sécurisé : si l'endpoint contient encore une notation provisoire (`<...>`) ou si
  `AUDIT_MAIL_DRY_RUN=true`, le module passe automatiquement en mode `SIMULE` et renvoie
  un aperçu exploitable dans l'interface sans planter.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any


def _is_placeholder(value: str) -> bool:
    v = value.strip()
    return (not v) or ("<" in v and ">" in v)


@dataclass
class AuditMailerConfig:
    endpoint: str = "https://<MAIL_API_HOST>/mail"
    api_key: str = "<MCP_API_KEY>"
    sender: str = "pricing-agent@example.com"
    default_recipient: str = "audit@example.com"
    dry_run: bool = True
    timeout_s: float = 30.0

    @classmethod
    def from_env(cls) -> "AuditMailerConfig":
        dry_run_env = os.getenv("AUDIT_MAIL_DRY_RUN", "true").strip().lower() in ("1", "true", "yes")
        return cls(
            endpoint=os.getenv("AUDIT_MAIL_ENDPOINT", "https://<MAIL_API_HOST>/mail").strip(),
            api_key=os.getenv("MCP_API_KEY", "<MCP_API_KEY>").strip(),
            sender=os.getenv("AUDIT_MAIL_FROM", "pricing-agent@example.com").strip(),
            default_recipient=os.getenv("AUDIT_MAIL_TO", "audit@example.com").strip(),
            dry_run=dry_run_env,
            timeout_s=min(float(os.getenv("AUDIT_MAIL_TIMEOUT_S", "30")), 60.0),
        )


class AuditMailer:
    """Connecteur d'envoi du rapport d'audit structuré."""

    def __init__(self, config: AuditMailerConfig | None = None) -> None:
        self.config = config or AuditMailerConfig.from_env()

    def is_live_ready(self) -> bool:
        """Retourne True uniquement si l'endpoint et la clé sont réels et dry_run=False."""
        if self.config.dry_run:
            return False
        if _is_placeholder(self.config.endpoint) or _is_placeholder(self.config.api_key):
            return False
        return True

    def send(self, mail_payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """Envoie (ou simule proprement) le mail d'audit.

        Signature compatible avec le hook `AuditMailerHook` du `PricingWorkflow` :
            retourne (statut, details_dict) avec statut dans {'ENVOYE', 'SIMULE', 'ERREUR'}.
        """
        recipient = mail_payload.get("to") or self.config.default_recipient
        subject = mail_payload.get("subject", "[Pricing Audit] Rapport de valorisation")
        body_text = mail_payload.get("body_text", "")

        api_body = {
            "from": self.config.sender,
            "to": recipient,
            "subject": subject,
            "body": body_text,
            "text": body_text,
        }

        if not self.is_live_ready():
            return (
                "SIMULE",
                {
                    "mode": "simulation_locale",
                    "raison": (
                        "Mode dry-run actif ou notation provisoire présente "
                        "(AUDIT_MAIL_ENDPOINT / MCP_API_KEY)."
                    ),
                    "endpoint_configure": self.config.endpoint,
                    "to": recipient,
                    "subject": subject,
                    "taille_caracteres": len(body_text),
                },
            )

        req = urllib.request.Request(
            self.config.endpoint,
            data=json.dumps(api_body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Ocp-Apim-Subscription-Key": self.config.api_key,
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_s) as resp:
                status_code = resp.status
                raw_resp = resp.read().decode("utf-8", errors="replace")[:300]
            return (
                "ENVOYE",
                {
                    "http_status": status_code,
                    "endpoint": self.config.endpoint,
                    "to": recipient,
                    "subject": subject,
                    "response_excerpt": raw_resp,
                },
            )
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            return (
                "ERREUR",
                {
                    "http_status": exc.code,
                    "endpoint": self.config.endpoint,
                    "error": detail,
                },
            )
        except urllib.error.URLError as exc:
            return (
                "ERREUR",
                {
                    "endpoint": self.config.endpoint,
                    "error": f"Endpoint mail injoignable : {exc.reason}",
                },
            )
