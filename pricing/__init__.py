"""Module `pricing` — Moteur financier déterministe de valorisation obligataire par comparables."""

from pricing.mock_data import (
    DEMO_TARGET_BONDS,
    get_mock_market_bonds,
    get_mock_observation_dates,
    get_mock_swap_curve,
)
from pricing.models import (
    MarketBond,
    PricingResult,
    ResilienceReport,
    ScoredComparable,
    SwapCurvePoint,
    TargetBond,
)
from pricing.panel_selector import select_comparable_panel
from pricing.swap_curve import (
    compute_yield_from_z_spread,
    evaluate_primary_attractiveness,
    interpolate_swap_rate,
)
from pricing.zspread_engine import price_bond, run_resilience_check

__all__ = [
    "DEMO_TARGET_BONDS",
    "MarketBond",
    "PricingResult",
    "ResilienceReport",
    "ScoredComparable",
    "SwapCurvePoint",
    "TargetBond",
    "compute_yield_from_z_spread",
    "evaluate_primary_attractiveness",
    "get_mock_market_bonds",
    "get_mock_observation_dates",
    "get_mock_swap_curve",
    "interpolate_swap_rate",
    "price_bond",
    "run_resilience_check",
    "select_comparable_panel",
]
