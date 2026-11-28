"""Client MCP JSON-RPC 2.0 en POST (Streamable HTTP).

- Un seul endpoint pour tous les outils : `MCP_SERVER_URL` (ex. https://<MCP_HOST>/mcp)
- Requêtes HTTP POST exclusivement (`initialize`, `tools/list`, `tools/call`).
- Authentification configurable : `Ocp-Apim-Subscription-Key`, `Authorization: Bearer`, ou `none`.
- Timeout <= 60 secondes.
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
class MCPClientConfig:
    url: str = "https://<MCP_HOST>/mcp"
    api_key: str = "<MCP_API_KEY>"
    auth_mode: str = "apim"  # 'apim' -> Ocp-Apim-Subscription-Key | 'bearer' -> Authorization | 'none'
    timeout_s: float = 55.0

    @classmethod
    def from_env(cls) -> "MCPClientConfig":
        return cls(
            url=os.getenv("MCP_SERVER_URL", "https://<MCP_HOST>/mcp").strip(),
            api_key=os.getenv("MCP_API_KEY", "<MCP_API_KEY>").strip(),
            auth_mode=os.getenv("MCP_AUTH_MODE", "apim").strip().lower(),
            timeout_s=min(float(os.getenv("MCP_TIMEOUT_S", "55")), 60.0),
        )


class UC3MCPClient:
    """Client JSON-RPC minimaliste et traçable pour interroger un serveur MCP."""

    def __init__(self, config: MCPClientConfig | None = None) -> None:
        self.config = config or MCPClientConfig.from_env()
        self._req_id = 0
        self.calls_count = 0

    def is_configured(self) -> bool:
        """Indique si l'URL et la clé (si requise) sont renseignées sans notation provisoire."""
        if _is_placeholder(self.config.url):
            return False
        if self.config.auth_mode != "none" and _is_placeholder(self.config.api_key):
            return False
        return True

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.config.auth_mode == "apim" and not _is_placeholder(self.config.api_key):
            headers["Ocp-Apim-Subscription-Key"] = self.config.api_key
        elif self.config.auth_mode == "bearer" and not _is_placeholder(self.config.api_key):
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    def _rpc_post(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        """Exécute un appel JSON-RPC 2.0 en POST avec diagnostic clair des codes HTTP."""
        self._req_id += 1
        self.calls_count += 1
        body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": self._req_id,
            "method": method,
        }
        if params is not None:
            body["params"] = params

        req = urllib.request.Request(
            self.config.url,
            data=json.dumps(body).encode("utf-8"),
            headers=self._build_headers(),
            method="POST",
        )

        try:
            with urllib.request.urlopen(req, timeout=self.config.timeout_s) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:250]
            if exc.code == 401:
                raise RuntimeError(
                    "401 Unauthorized sur MCP : vérifiez MCP_API_KEY et le mode d'authentification."
                ) from exc
            if exc.code == 404:
                raise RuntimeError(
                    f"404 Not Found sur {self.config.url} : vérifiez le chemin /mcp "
                    "(les outils s'appellent via tools/call, pas dans l'URL)."
                ) from exc
            if exc.code == 405:
                raise RuntimeError("405 Bad Method : l'endpoint MCP n'accepte que POST.") from exc
            if exc.code == 504:
                raise RuntimeError(
                    "504 Gateway Timeout (> 60 s) : réduisez le périmètre de la requête MCP."
                ) from exc
            raise RuntimeError(f"Erreur HTTP {exc.code} sur MCP : {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Serveur MCP injoignable ({self.config.url}) : {exc.reason}") from exc

        # Certains serveurs streamable HTTP renvoient des lignes SSE `data: {...}`
        parsed = self._parse_response(raw)
        if "error" in parsed:
            raise RuntimeError(f"Erreur JSON-RPC renvoyée par MCP : {parsed['error']}")
        return parsed.get("result", parsed)

    @staticmethod
    def _parse_response(raw: str) -> dict[str, Any]:
        text = raw.strip()
        if text.startswith("{"):
            return json.loads(text)
        # Fallback SSE (Server-Sent Events) : extraire le dernier bloc JSON `data:`
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("data:"):
                payload = line[len("data:"):].strip()
                if payload.startswith("{"):
                    return json.loads(payload)
        return {"raw_text": text}

    def initialize(self) -> dict[str, Any]:
        """Échange 1 du protocole MCP : présentation client/serveur."""
        return self._rpc_post(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "proposition-pi-robot-uc3", "version": "1.0.0"},
            },
        )

    def list_tools(self) -> list[dict[str, Any]]:
        """Échange 2 du protocole MCP : découverte du catalogue d'outils disponibles."""
        result = self._rpc_post("tools/list", {})
        return list(result.get("tools", []))

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Échange 3 du protocole MCP : exécution d'un outil avec arguments JSON."""
        return self._rpc_post(
            "tools/call",
            {
                "name": tool_name,
                "arguments": arguments or {},
            },
        )
