"""État partagé (carnet de bord) du workflow de pricing obligataire (Cas d'usage #3).

Principe clé :
Un seul objet `WorkflowState` circule d'une étape à l'autre :
    Analyse requête -> Données & Panel -> Calcul Pricing -> Contrôle -> Trace d'audit.
Chaque étape enrichit cet état et ajoute une entrée horodatée dans `events`,
ce qui garantit une traçabilité 100 % exacte (sans risque qu'un LLM invente un chiffre).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal
from uuid import uuid4

from pricing.models import PricingResult, SwapCurvePoint, TargetBond

VerdictContradictoire = Literal["VALIDE", "VALIDE_AVEC_RESERVES", "A_REVOIR"]


@dataclass
class AuditEvent:
    """Entrée horodatée du journal d'exécution pas à pas (alignée sur pricing_audit_events)."""

    step_order: int
    step_name: str
    actor: str           # 'workflow' | 'primary_agent' | 'critic_agent' | 'sql' | 'mcp' | 'mailer'
    status: str          # 'OK' | 'WARNING' | 'ERROR'
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CriticFeedback:
    """Avis structuré issu de l'étape de contrôle (agent contradictoire ou règles de secours)."""

    verdict: VerdictContradictoire
    score_confiance_pct: int
    alertes: list[str] = field(default_factory=list)
    points_forts: list[str] = field(default_factory=list)
    recommandation_gerant: str = ""
    source: str = "regles_deterministes"  # 'critic_agent_mistral' | 'regles_deterministes'

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FrugalityMetrics:
    """Compteurs de performance et frugalité (tokens, appels outils, durée)."""

    llm_modele: str = "aucun (mode deterministe)"
    llm_tokens_entree: int = 0
    llm_tokens_sortie: int = 0
    mcp_appels_nb: int = 0
    sql_requetes_nb: int = 0
    duree_totale_ms: int = 0

    @property
    def total_tokens(self) -> int:
        return self.llm_tokens_entree + self.llm_tokens_sortie

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["total_tokens"] = self.total_tokens
        return data


@dataclass
class WorkflowState:
    """Dossier complet d'une exécution de pricing, transmis d'étape en étape."""

    date_observation: str
    data_source_mode: str = "mock"  # 'mock' | 'postgresql' | 'mcp'
    raw_request: str = ""
    run_id: str = field(default_factory=lambda: str(uuid4()))
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    # Étape 1 : Demande structurée
    target_bond: TargetBond | None = None

    # Étape 2 : Données de marché & couverture
    nb_obligations_univers: int = 0
    swap_curve: list[SwapCurvePoint] = field(default_factory=list)
    simulation_perte_info: dict[str, Any] | None = None

    # Étape 3 : Résultat financier déterministe
    pricing_result: PricingResult | None = None

    # Étape 4 : Contrôle / Agent contradictoire
    critic_feedback: CriticFeedback | None = None

    # Étape 5 : Restitution, persistance & préparation du mail d'audit
    executive_summary: str = ""
    audit_mail_payload: dict[str, Any] = field(default_factory=dict)
    audit_mail_statut: str = "NON_ENVOYE"  # 'NON_ENVOYE' | 'PRET' | 'ENVOYE' | 'SIMULE' | 'ERREUR'
    db_persisted: bool = False

    # Traçabilité & frugalité
    frugality: FrugalityMetrics = field(default_factory=FrugalityMetrics)
    events: list[AuditEvent] = field(default_factory=list)

    def add_event(
        self,
        step_name: str,
        actor: str,
        status: str,
        message: str,
        details: dict[str, Any] | None = None,
        duration_ms: int = 0,
    ) -> None:
        """Ajoute une étape horodatée dans le journal d'audit."""
        self.events.append(
            AuditEvent(
                step_order=len(self.events) + 1,
                step_name=step_name,
                actor=actor,
                status=status,
                message=message,
                details=details or {},
                duration_ms=duration_ms,
            )
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "created_at": self.created_at,
            "date_observation": self.date_observation,
            "data_source_mode": self.data_source_mode,
            "raw_request": self.raw_request,
            "target_bond": self.target_bond.to_dict() if self.target_bond else None,
            "nb_obligations_univers": self.nb_obligations_univers,
            "simulation_perte_info": self.simulation_perte_info,
            "pricing_result": self.pricing_result.to_dict() if self.pricing_result else None,
            "critic_feedback": self.critic_feedback.to_dict() if self.critic_feedback else None,
            "executive_summary": self.executive_summary,
            "audit_mail_payload": self.audit_mail_payload,
            "audit_mail_statut": self.audit_mail_statut,
            "db_persisted": self.db_persisted,
            "frugality": self.frugality.to_dict(),
            "events": [e.to_dict() for e in self.events],
        }
