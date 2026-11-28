"""Structures de données métier pour le moteur de pricing obligataire (Cas d'usage #3).

Toutes les structures sont typées avec des dataclasses standard (sans dépendance
lourde) et sérialisables en dictionnaire/JSON pour alimenter le workflow,
PostgreSQL (`app_audit`), l'agent contradictoire et le mail d'audit.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

NiveauComplexite = Literal["SIMPLE", "INTERMEDIAIRE", "COMPLEXE"]


@dataclass
class TargetBond:
    """Caractéristiques de la nouvelle obligation à pricer sur le marché primaire."""

    emetteur: str
    secteur: str
    rating: str
    maturite_annees: float
    seniorite: str = "Senior Unsecured"
    devise: str = "EUR"
    type_taux: str = "FIXE"
    type_call: str = "BULLET"        # Ex: BULLET, MAKE_WHOLE, CALLABLE_7NC5
    label_esg: str = "NONE"          # Ex: NONE, GREEN, SOCIAL, SLB
    z_spread_propose_bps: float | None = None  # Optionnel : niveau proposé par la table
    yield_propose_pct: float | None = None     # Optionnel : yield primaire proposé

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MarketBond:
    """Obligation existante du marché secondaire (issue du schéma PRICING ou mock)."""

    isin: str
    date_observation: str            # Format ISO YYYY-MM-DD
    emetteur: str
    secteur: str
    rating: str
    seniorite: str
    devise: str
    maturite_annees: float
    z_spread_bps: float
    yield_pct: float | None = None
    coupon_pct: float | None = None
    type_taux: str = "FIXE"
    type_call: str = "BULLET"
    label_esg: str = "NONE"
    bid_ask_spread_bps: float = 5.0
    date_maturite: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SwapCurvePoint:
    """Point de la courbe swap EUR 6M (courbe de référence taux sans risque)."""

    date_observation: str
    maturite_annees: float
    taux_swap_pct: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScoredComparable:
    """Obligation du marché secondaire enrichie de son score de similarité et de son poids."""

    bond: MarketBond
    retenue_dans_panel: bool
    score_similarite: float          # Compris entre 0.0 et 1.0
    poids_pricing: float = 0.0       # Somme = 1.0 sur les obligations retenues
    ecart_notches: int = 0
    ecart_maturite_annees: float = 0.0
    ajustement_individuel_bps: float = 0.0
    z_spread_ajuste_bps: float = 0.0
    motif_selection_exclusion: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "isin": self.bond.isin,
            "emetteur": self.bond.emetteur,
            "secteur": self.bond.secteur,
            "rating": self.bond.rating,
            "seniorite": self.bond.seniorite,
            "maturite_annees": self.bond.maturite_annees,
            "type_call": self.bond.type_call,
            "label_esg": self.bond.label_esg,
            "z_spread_bps": self.bond.z_spread_bps,
            "yield_pct": self.bond.yield_pct,
            "bid_ask_spread_bps": self.bond.bid_ask_spread_bps,
            "retenue_dans_panel": self.retenue_dans_panel,
            "score_similarite": round(self.score_similarite, 4),
            "poids_pricing": round(self.poids_pricing, 6),
            "ecart_notches": self.ecart_notches,
            "ecart_maturite_annees": round(self.ecart_maturite_annees, 3),
            "ajustement_individuel_bps": round(self.ajustement_individuel_bps, 2),
            "z_spread_ajuste_bps": round(self.z_spread_ajuste_bps, 2),
            "motif_selection_exclusion": self.motif_selection_exclusion,
        }


@dataclass
class ResilienceReport:
    """Résultat du test de stabilité / résilience (Leave-One-Out)."""

    z_spread_reference_bps: float
    min_z_spread_loo_bps: float
    max_z_spread_loo_bps: float
    max_ecart_bps: float
    obligation_la_plus_influente: str | None = None
    scenarios_loo: list[dict[str, Any]] = field(default_factory=list)
    est_stable: bool = True

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PricingResult:
    """Résultat complet et traçable d'une estimation de pricing à une date d'observation."""

    date_observation: str
    target_bond: TargetBond
    niveau_complexite: NiveauComplexite
    methode_retenue: str
    z_spread_estime_bps: float
    z_spread_ic_bas_bps: float
    z_spread_ic_haut_bps: float
    taux_swap_eur6m_pct: float
    swap_extrapole: bool
    yield_estime_pct: float
    ajustements_bps: dict[str, float]
    panel_retenu: list[ScoredComparable]
    obligations_ecartees: list[ScoredComparable]
    resilience: ResilienceReport
    explication_deterministe: str
    attractivite_primaire: dict[str, Any] | None = None
    avertissements_techniques: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date_observation": self.date_observation,
            "target_bond": self.target_bond.to_dict(),
            "niveau_complexite": self.niveau_complexite,
            "methode_retenue": self.methode_retenue,
            "z_spread_estime_bps": round(self.z_spread_estime_bps, 2),
            "z_spread_ic_bas_bps": round(self.z_spread_ic_bas_bps, 2),
            "z_spread_ic_haut_bps": round(self.z_spread_ic_haut_bps, 2),
            "taux_swap_eur6m_pct": round(self.taux_swap_eur6m_pct, 4),
            "swap_extrapole": self.swap_extrapole,
            "yield_estime_pct": round(self.yield_estime_pct, 4),
            "ajustements_bps": {k: round(v, 2) for k, v in self.ajustements_bps.items()},
            "nb_comparables_retenus": len(self.panel_retenu),
            "panel_retenu": [c.to_dict() for c in self.panel_retenu],
            "obligations_ecartees": [c.to_dict() for c in self.obligations_ecartees],
            "resilience": self.resilience.to_dict(),
            "explication_deterministe": self.explication_deterministe,
            "attractivite_primaire": self.attractivite_primaire,
            "avertissements_techniques": self.avertissements_techniques,
        }
