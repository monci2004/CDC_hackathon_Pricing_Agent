"""Jeux de données PROVISOIRES (MOCKS) pour développer et tester le Cas d'usage #3
hors ligne (données synthétiques fictives de démonstration).

AVERTISSEMENT IMPORTANT :
- Ces données sont 100 % FICTIVES et PROVISOIRES.
- Elles reproduisent la structure attendue du Cas d'usage #3 :
    * Deux dates d'observation distinctes :
        - Date 1 : 2026-09-15 (marché calme, taux swap modérés, spreads serrés)
        - Date 2 : 2026-10-15 (remontée des taux de +20 à +25 bps et écartement crédit)
    * Trois profils de test pré-construits :
        1. CAS SIMPLE        : Émetteur bien représenté (courbe propre fournie)
        2. CAS INTERMÉDIAIRE : Peu de points propres, mais pairs sectoriels nombreux
        3. CAS COMPLEXE      : Nouvel émetteur absent, peu de pairs, label ESG + Call atypique
"""

from __future__ import annotations

from pricing.models import MarketBond, SwapCurvePoint, TargetBond

# ---------------------------------------------------------------------------
# 1. Courbes Swap EUR 6M PROVISOIRES sur deux dates d'observation
# ---------------------------------------------------------------------------

MOCK_SWAP_CURVES: dict[str, list[SwapCurvePoint]] = {
    "2026-09-15": [
        SwapCurvePoint("2026-09-15", 1.0, 2.35),
        SwapCurvePoint("2026-09-15", 2.0, 2.40),
        SwapCurvePoint("2026-09-15", 3.0, 2.48),
        SwapCurvePoint("2026-09-15", 5.0, 2.62),
        SwapCurvePoint("2026-09-15", 7.0, 2.74),
        SwapCurvePoint("2026-09-15", 10.0, 2.90),
        SwapCurvePoint("2026-09-15", 15.0, 3.08),
        SwapCurvePoint("2026-09-15", 20.0, 3.16),
        SwapCurvePoint("2026-09-15", 30.0, 3.20),
    ],
    "2026-10-15": [
        SwapCurvePoint("2026-10-15", 1.0, 2.50),
        SwapCurvePoint("2026-10-15", 2.0, 2.58),
        SwapCurvePoint("2026-10-15", 3.0, 2.68),
        SwapCurvePoint("2026-10-15", 5.0, 2.85),
        SwapCurvePoint("2026-10-15", 7.0, 2.98),
        SwapCurvePoint("2026-10-15", 10.0, 3.15),
        SwapCurvePoint("2026-10-15", 15.0, 3.32),
        SwapCurvePoint("2026-10-15", 20.0, 3.40),
        SwapCurvePoint("2026-10-15", 30.0, 3.44),
    ],
}


# ---------------------------------------------------------------------------
# 2. Univers d'obligations secondaires PROVISOIRE (Date 1 et Date 2)
# ---------------------------------------------------------------------------

def _build_date_2_bonds(date_1_bonds: list[MarketBond]) -> list[MarketBond]:
    """Dérive le jeu de données Date 2 (2026-10-15) avec un choc de marché réaliste :
    +22 bps environ sur les taux swap et un écartement des Z-spreads crédit
    dépendant de la qualité de crédit (+6 bps sur A/AA, +11 bps sur BBB, +18 bps sur BB).
    """
    date_2: list[MarketBond] = []
    for b in date_1_bonds:
        if b.rating.startswith(("AAA", "AA")):
            spread_shift = 5.0
        elif b.rating.startswith("A"):
            spread_shift = 7.5
        elif b.rating.startswith("BBB"):
            spread_shift = 12.0
        else:
            spread_shift = 18.0

        # Léger écartement supplémentaire sur les maturités longues (> 8 ans)
        if b.maturite_annees >= 8.0:
            spread_shift += 3.0

        new_z = round(b.z_spread_bps + spread_shift, 2)
        new_yield = round(b.yield_pct + 0.23 + spread_shift / 100.0, 4) if b.yield_pct is not None else None
        date_2.append(
            MarketBond(
                isin=b.isin,
                date_observation="2026-10-15",
                emetteur=b.emetteur,
                secteur=b.secteur,
                rating=b.rating,
                seniorite=b.seniorite,
                devise=b.devise,
                maturite_annees=b.maturite_annees,
                z_spread_bps=new_z,
                yield_pct=new_yield,
                coupon_pct=b.coupon_pct,
                type_taux=b.type_taux,
                type_call=b.type_call,
                label_esg=b.label_esg,
                bid_ask_spread_bps=round(b.bid_ask_spread_bps + 1.0, 1),
            )
        )
    return date_2


_DATE_1_BONDS: list[MarketBond] = [
    # --- Courbe fournie : EnergieCore SA (pour tester le CAS SIMPLE) ---
    MarketBond("FR00MOCK0001", "2026-09-15", "EnergieCore SA", "Utilities", "BBB+", "Senior Unsecured", "EUR", 2.5, 72.0, 3.16, 3.00, "FIXE", "BULLET", "NONE", 3.5),
    MarketBond("FR00MOCK0002", "2026-09-15", "EnergieCore SA", "Utilities", "BBB+", "Senior Unsecured", "EUR", 5.0, 95.0, 3.57, 3.50, "FIXE", "BULLET", "NONE", 4.0),
    MarketBond("FR00MOCK0003", "2026-09-15", "EnergieCore SA", "Utilities", "BBB+", "Senior Unsecured", "EUR", 7.0, 112.0, 3.86, 3.75, "FIXE", "BULLET", "GREEN", 4.5),
    MarketBond("FR00MOCK0004", "2026-09-15", "EnergieCore SA", "Utilities", "BBB+", "Senior Unsecured", "EUR", 10.0, 134.0, 4.24, 4.10, "FIXE", "BULLET", "NONE", 5.0),
    MarketBond("FR00MOCK0005", "2026-09-15", "EnergieCore SA", "Utilities", "BBB+", "Senior Unsecured", "EUR", 14.0, 156.0, 4.61, 4.40, "FIXE", "BULLET", "NONE", 6.5),

    # --- Pairs Utilities (pour CAS INTERMÉDIAIRE et secours) ---
    MarketBond("FR00MOCK0006", "2026-09-15", "EauTerritoires SA", "Utilities", "BBB", "Senior Unsecured", "EUR", 4.5, 102.0, 3.60, 3.50, "FIXE", "BULLET", "NONE", 4.5),
    MarketBond("FR00MOCK0007", "2026-09-15", "EauTerritoires SA", "Utilities", "BBB", "Senior Unsecured", "EUR", 12.0, 152.0, 4.49, 4.30, "FIXE", "BULLET", "NONE", 5.5),
    MarketBond("FR00MOCK0008", "2026-09-15", "GridEurope NV", "Utilities", "BBB+", "Senior Unsecured", "EUR", 6.0, 106.0, 3.74, 3.60, "FIXE", "BULLET", "GREEN", 4.0),
    MarketBond("FR00MOCK0009", "2026-09-15", "GridEurope NV", "Utilities", "BBB+", "Senior Unsecured", "EUR", 8.0, 121.0, 4.00, 3.90, "FIXE", "BULLET", "NONE", 4.5),
    MarketBond("FR00MOCK0010", "2026-09-15", "IberPower SA", "Utilities", "BBB", "Senior Unsecured", "EUR", 7.5, 126.0, 4.03, 3.95, "FIXE", "BULLET", "GREEN", 5.0),
    MarketBond("FR00MOCK0011", "2026-09-15", "NordicGrid AB", "Utilities", "A-", "Senior Unsecured", "EUR", 7.0, 94.0, 3.68, 3.50, "FIXE", "BULLET", "GREEN", 4.0),
    # Outlier volontaire dans le secteur Utilities (pour tester la robustesse & l'agent contradictoire)
    MarketBond("FR00MOCK0012", "2026-09-15", "DistressUtil SpA", "Utilities", "BBB", "Senior Unsecured", "EUR", 7.0, 265.0, 5.39, 5.10, "FIXE", "BULLET", "NONE", 28.0),

    # --- Secteur Banques / Financials ---
    MarketBond("FR00MOCK0013", "2026-09-15", "BanqueHexagone SA", "Financials", "A+", "Senior Preferred", "EUR", 3.0, 58.0, 3.06, 3.00, "FIXE", "BULLET", "NONE", 3.0),
    MarketBond("FR00MOCK0014", "2026-09-15", "BanqueHexagone SA", "Financials", "A+", "Senior Preferred", "EUR", 6.0, 76.0, 3.44, 3.35, "FIXE", "BULLET", "NONE", 3.5),
    MarketBond("FR00MOCK0015", "2026-09-15", "BanqueHexagone SA", "Financials", "A-", "Senior Non-Preferred", "EUR", 6.0, 108.0, 3.76, 3.65, "FIXE", "BULLET", "NONE", 4.5),
    MarketBond("FR00MOCK0016", "2026-09-15", "CreditRhone SA", "Financials", "A", "Senior Preferred", "EUR", 5.0, 72.0, 3.34, 3.25, "FIXE", "BULLET", "GREEN", 4.0),
    MarketBond("FR00MOCK0017", "2026-09-15", "CreditRhone SA", "Financials", "BBB+", "Tier 2", "EUR", 10.0, 185.0, 4.75, 4.60, "FIXE", "CALLABLE_10NC5", "NONE", 8.0),

    # --- Secteur Infrastructure & Transport (pour CAS COMPLEXE) ---
    MarketBond("FR00MOCK0018", "2026-09-15", "RailFret Europe", "Infrastructure", "BBB-", "Senior Unsecured", "EUR", 6.5, 148.0, 4.19, 4.10, "FIXE", "BULLET", "NONE", 6.5),
    MarketBond("FR00MOCK0019", "2026-09-15", "AutoroutesSud SA", "Infrastructure", "BBB", "Senior Unsecured", "EUR", 9.0, 136.0, 4.21, 4.00, "FIXE", "BULLET", "NONE", 5.5),
    MarketBond("FR00MOCK0020", "2026-09-15", "PortAtlantique SAS", "Infrastructure", "BBB-", "Senior Unsecured", "EUR", 8.5, 162.0, 4.44, 4.25, "FIXE", "CALLABLE_8NC6", "GREEN", 8.5),
    MarketBond("FR00MOCK0021", "2026-09-15", "CleanMobilité GmbH", "Industrie", "BB+", "Senior Unsecured", "EUR", 7.0, 215.0, 4.89, 4.75, "FIXE", "CALLABLE_7NC4", "GREEN", 11.0),

    # --- Titre dans une autre devise (doit être écarté par filtre devise) ---
    MarketBond("US00MOCK0022", "2026-09-15", "EnergieCore SA", "Utilities", "BBB+", "Senior Unsecured", "USD", 8.0, 130.0, 5.10, 5.00, "FIXE", "BULLET", "NONE", 5.0),
]

MOCK_MARKET_BONDS: dict[str, list[MarketBond]] = {
    "2026-09-15": _DATE_1_BONDS,
    "2026-10-15": _build_date_2_bonds(_DATE_1_BONDS),
}


# ---------------------------------------------------------------------------
# 3. Scénarios de démonstration (Cas simple / intermédiaire / complexe)
# ---------------------------------------------------------------------------

DEMO_TARGET_BONDS: dict[str, TargetBond] = {
    "cas_simple": TargetBond(
        emetteur="EnergieCore SA",
        secteur="Utilities",
        rating="BBB+",
        maturite_annees=8.0,
        seniorite="Senior Unsecured",
        devise="EUR",
        type_taux="FIXE",
        type_call="BULLET",
        label_esg="NONE",
        z_spread_propose_bps=128.0,
    ),
    "cas_intermediaire": TargetBond(
        emetteur="EauTerritoires SA",
        secteur="Utilities",
        rating="BBB",
        maturite_annees=7.0,
        seniorite="Senior Unsecured",
        devise="EUR",
        type_taux="FIXE",
        type_call="BULLET",
        label_esg="NONE",
        z_spread_propose_bps=125.0,
    ),
    "cas_complexe": TargetBond(
        emetteur="HydroVert Infrastructures SAS",
        secteur="Infrastructure",
        rating="BBB-",
        maturite_annees=7.5,
        seniorite="Senior Unsecured",
        devise="EUR",
        type_taux="FIXE",
        type_call="CALLABLE_7NC5",
        label_esg="GREEN",
        z_spread_propose_bps=175.0,
    ),
}


def get_mock_observation_dates() -> list[str]:
    """Retourne les deux dates d'observation disponibles dans le jeu provisoire."""
    return sorted(MOCK_MARKET_BONDS.keys())


def get_mock_swap_curve(date_observation: str) -> list[SwapCurvePoint]:
    """Retourne la courbe swap EUR 6M provisoire pour une date donnée."""
    if date_observation not in MOCK_SWAP_CURVES:
        raise ValueError(
            f"Date d'observation inconnue ({date_observation}). "
            f"Dates disponibles : {list(MOCK_SWAP_CURVES.keys())}"
        )
    return list(MOCK_SWAP_CURVES[date_observation])


def get_mock_market_bonds(date_observation: str) -> list[MarketBond]:
    """Retourne les obligations secondaires provisoires pour une date donnée."""
    if date_observation not in MOCK_MARKET_BONDS:
        raise ValueError(
            f"Date d'observation inconnue ({date_observation}). "
            f"Dates disponibles : {list(MOCK_MARKET_BONDS.keys())}"
        )
    return list(MOCK_MARKET_BONDS[date_observation])
