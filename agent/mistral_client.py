"""Client léger et frugal pour l'API Mistral AI (sans dépendance lourde obligatoire).

Points clés (sécurité & frugalité) :
- Aucune clé API en dur : lecture exclusive via la variable d'environnement `MISTRAL_API_KEY`.
- Par défaut, privilégie `mistral-small-latest` (rapide et économe en tokens — critère ESG),
  surchargeable par `MISTRAL_MODEL` (ex. `mistral-large-latest` ou `mistral-medium-latest`).
- Retourne toujours le décompte exact des tokens (`input_tokens`, `output_tokens`) pour la
  traçabilité et la frugalité.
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
    return (not v) or (v.startswith("<") and v.endswith(">"))


@dataclass
class MistralConfig:
    api_key: str
    model: str = "mistral-small-latest"
    base_url: str = "https://api.mistral.ai/v1/chat/completions"
    timeout_s: float = 45.0

    @classmethod
    def from_env(cls) -> "MistralConfig":
        return cls(
            api_key=os.getenv("MISTRAL_API_KEY", "<MISTRAL_API_KEY>").strip(),
            model=os.getenv("MISTRAL_MODEL", "mistral-small-latest").strip() or "mistral-small-latest",
            base_url=os.getenv(
                "MISTRAL_API_BASE_URL",
                "https://api.mistral.ai/v1/chat/completions",
            ).strip(),
            timeout_s=float(os.getenv("MISTRAL_TIMEOUT_S", "45")),
        )


class MistralChatClient:
    """Client HTTP minimaliste pour interroger un modèle Mistral en mode texte ou JSON strict."""

    def __init__(self, config: MistralConfig | None = None) -> None:
        self.config = config or MistralConfig.from_env()

    def is_configured(self) -> bool:
        """Vérifie qu'une vraie clé Mistral est disponible (pas vide ni notation provisoire)."""
        return not _is_placeholder(self.config.api_key)

    def chat(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 500,
        json_mode: bool = False,
    ) -> tuple[str, dict[str, int]]:
        """Envoie une requête concise à Mistral et retourne (texte, usage_tokens)."""
        if not self.is_configured():
            raise RuntimeError(
                "MISTRAL_API_KEY non configurée (valeur vide ou notation provisoire <MISTRAL_API_KEY>)."
            )

        payload: dict[str, Any] = {
            "model": self.config.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            self.config.base_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self.config.api_key}",
            },
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_s) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"Erreur HTTP Mistral {exc.code} : {body[:300]}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Connexion impossible à l'API Mistral : {exc.reason}") from exc

        data = json.loads(raw)
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("Réponse Mistral vide (champ 'choices' absent).")

        content = (choices[0].get("message") or {}).get("content", "")
        usage_raw = data.get("usage") or {}
        usage = {
            "input_tokens": int(usage_raw.get("prompt_tokens", 0)),
            "output_tokens": int(usage_raw.get("completion_tokens", 0)),
        }
        return content.strip(), usage
