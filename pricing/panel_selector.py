"""Sélection explicable et scoring multicritère du panel d'obligations comparables.

Rôle métier (Front Office Crédit — Pricing par comparables) :
- Filtrer l'univers secondaire selon des règles dures (devise, type de taux, liquidité).
- Écarter les anomalies flagrantes (outliers de spread / illiquidité extrême) avec motif tracé.
- Calculer un score de similarité transparent entre 0 et 1 pour chaque obligation candidate.
- Qualifier automatiquement le niveau de complexité : SIMPLE, INTERMEDIAIRE ou COMPLEXE.
"""

from __future__ import annotations

import math
from statistics import median

from pricing.models import (
    MarketBond,
    NiveauComplexite,
    ScoredComparable,
    TargetBond,
)

# Échelle numérique standard des notations crédit (1 = meilleure qualité, 18 = plus risqué)
RATING_SCALE: dict[str, int] = {
    "AAA": 1,
    "AA+": 2,
    "AA": 3,
    "AA-": 4,
    "A+": 5,
    "A": 6,
    "A-": 7,
    "BBB+": 8,
    "BBB": 9,
    "BBB-": 10,
    "BB+": 11,
    "BB": 12,
    "BB-": 13,
    "B+": 14,
    "B": 15,
    "B-": 16,
    "CCC+": 17,
    "CCC": 18,
}

# Hiérarchie des rangs de séniorité (rang élevé = plus subordonné = spread plus élevé)
# Inclut les libellés standards + les 6 valeurs réelles Bloomberg de pricing.obligations_*
SENIORITY_ORDER: dict[str, int] = {
    "1ST LIEN SECURED": 1,
    "COVERED": 1,
    "SECURED": 2,
    "SENIOR PREFERRED": 2,
    "SR PREFERRED": 2,
    "SR UNSECURED": 3,
    "SENIOR UNSECURED": 3,
    "SENIOR BAIL-IN": 4,
    "SENIOR NON-PREFERRED": 4,
    "SR NON-PREFERRED": 4,
    "SUBORDINATED UNSECURED": 5,
    "SUBORDINATED": 5,
    "TIER 2": 5,
    "JR SUBORDINATED UNSECURED": 6,
    "AT1": 6,
}

# Proximité sectorielle (secteurs considérés comme cousins en cas complexe — FR + Bloomberg)
NEIGHBOR_SECTORS: dict[str, set[str]] = {
    "UTILITIES": {"INFRASTRUCTURE", "ENERGIE", "ENERGY", "INDUSTRIAL"},
    "ENERGY": {"UTILITIES", "BASIC MATERIALS", "INDUSTRIAL"},
    "INFRASTRUCTURE": {"UTILITIES", "TRANSPORT", "INDUSTRIE", "INDUSTRIAL"},
    "FINANCIALS": {"FINANCIAL", "BANQUES", "ASSURANCE"},
    "FINANCIAL": {"FINANCIALS", "BANQUES", "ASSURANCE"},
    "INDUSTRIE": {"INDUSTRIAL", "INFRASTRUCTURE", "CORPORATE", "BASIC MATERIALS"},
    "INDUSTRIAL": {"INDUSTRIE", "BASIC MATERIALS", "ENERGY", "UTILITIES"},
    "COMMUNICATIONS": {"TECHNOLOGY", "CONSUMER, CYCLICAL"},
    "TECHNOLOGY": {"COMMUNICATIONS", "INDUSTRIAL"},
    "HEALTH CARE": {"CONSUMER, NON-CYCLICAL"},
    "CONSUMER, NON-CYCLICAL": {"HEALTH CARE", "CONSUMER, CYCLICAL"},
    "CONSUMER, CYCLICAL": {"CONSUMER, NON-CYCLICAL", "COMMUNICATIONS", "INDUSTRIAL"},
    "BASIC MATERIALS": {"ENERGY", "INDUSTRIAL"},
}


def normalize_text(value: str | None) -> str:
    return (value or "").strip().upper()


def normalize_coupon_type(value: str | None) -> str:
    """Aligne les libellés français/anglais de type de coupon (FIXE <-> FIXED, etc.)."""
    norm = normalize_text(value).replace("_", " ")
    if norm in ("FIXE", "FIXED"):
        return "FIXED"
    if norm in ("VARIABLE", "FLOATING", "FLOTTANT"):
        return "VARIABLE"
    if norm in ("ZERO COUPON", "ZERO"):
        return "ZERO COUPON"
    if norm in ("STEP CPN", "STEP-UP", "STEP UP"):
        return "STEP CPN"
    return norm or "FIXED"


def rating_to_notch(rating: str) -> int:
    """Convertit un rating S&P/Fitch en entier. Retourne 9 (BBB) par défaut si inconnu."""
    return RATING_SCALE.get(normalize_text(rating), 9)


def is_callable(type_call: str | None) -> bool:
    norm = normalize_text(type_call)
    return norm not in ("", "BULLET", "AT MATURITY", "NONE", "NON_CALLABLE", "MAKE_WHOLE")


def has_esg_label(label_esg: str | None) -> bool:
    norm = normalize_text(label_esg)
    return norm not in ("", "NONE", "NON", "CONVENTIONNEL", "CONVENTIONAL")


def _detect_spread_outliers(bonds: list[MarketBond]) -> set[str]:
    """Identifie les ISINs présentant un Z-spread manifestement aberrant (règle robuste MAD).

    Utilisé pour éviter qu'un titre en difficulté (distressed) ne fausse le panel sectoriel.
    """
    if len(bonds) < 4:
        return set()

    spreads = [b.z_spread_bps for b in bonds]
    med = median(spreads)
    abs_devs = [abs(s - med) for s in spreads]
    mad = median(abs_devs)

    # Seuil minimal de 25 bps pour ne pas exclure des titres sains sur un secteur très serré
    ecart_robuste = max(mad * 1.4826, 25.0)
    outliers: set[str] = set()
    for b in bonds:
        if abs(b.z_spread_bps - med) > 3.5 * ecart_robuste:
            outliers.add(b.isin)
    return outliers


def compute_similarity_score(target: TargetBond, bond: MarketBond) -> tuple[float, int, float, str]:
    """Calcule un score de similarité explicable dans [0, 1] entre l'obligation cible et un titre.

    Pondération métier :
    - Proximité de rating (notches) : 28 %
    - Secteur                        : 22 %
    - Rang de séniorité              : 18 %
    - Proximité de maturité          : 18 %
    - Structure (Call & ESG)         :  8 %
    - Liquidité (Bid-Ask)            :  6 %
    + Bonus fort (+0.20, plafonné à 1.0) si même émetteur et même séniorité.
    """
    same_issuer = normalize_text(target.emetteur) == normalize_text(bond.emetteur)
    target_sector = normalize_text(target.secteur)
    bond_sector = normalize_text(bond.secteur)
    same_sector = target_sector == bond_sector
    neighbor_sector = bond_sector in NEIGHBOR_SECTORS.get(target_sector, set())

    # 1. Rating (écart en crans / notches)
    notch_diff = abs(rating_to_notch(target.rating) - rating_to_notch(bond.rating))
    score_rating = max(0.0, 1.0 - 0.22 * notch_diff)

    # 2. Secteur
    if same_sector:
        score_sector = 1.0
    elif neighbor_sector:
        score_sector = 0.55
    else:
        score_sector = 0.15

    # 3. Rang de séniorité
    sen_t = SENIORITY_ORDER.get(normalize_text(target.seniorite), 3)
    sen_b = SENIORITY_ORDER.get(normalize_text(bond.seniorite), 3)
    sen_diff = abs(sen_t - sen_b)
    if sen_diff == 0:
        score_seniority = 1.0
    elif sen_diff == 1:
        score_seniority = 0.45
    else:
        score_seniority = 0.05

    # 4. Maturité (décroissance douce : ~0.78 à 1 an d'écart, ~0.47 à 3 ans, ~0.22 à 6 ans)
    mat_diff = abs(target.maturite_annees - bond.maturite_annees)
    score_maturity = math.exp(-0.25 * mat_diff)

    # 5. Structure (Call + ESG)
    call_match = 1.0 if (is_callable(target.type_call) == is_callable(bond.type_call)) else 0.35
    esg_match = 1.0 if (has_esg_label(target.label_esg) == has_esg_label(bond.label_esg)) else 0.65
    score_structure = 0.65 * call_match + 0.35 * esg_match

    # 6. Liquidité (bid-ask faible = meilleure fiabilité du prix observé)
    score_liquidity = max(0.0, min(1.0, 1.0 - max(0.0, bond.bid_ask_spread_bps - 3.0) / 20.0))

    score = (
        0.28 * score_rating
        + 0.22 * score_sector
        + 0.18 * score_seniority
        + 0.18 * score_maturity
        + 0.08 * score_structure
        + 0.06 * score_liquidity
    )

    motifs: list[str] = []
    if same_issuer and sen_diff == 0:
        score = min(1.0, score + 0.20)
        motifs.append("même émetteur & même séniorité")
    elif same_issuer:
        score = min(1.0, score + 0.08)
        motifs.append("même émetteur (séniorité différente)")

    if same_sector:
        motifs.append(f"même secteur ({bond.secteur})")
    elif neighbor_sector:
        motifs.append(f"secteur voisin ({bond.secteur})")

    motifs.append(f"écart rating {notch_diff} cran(s)")
    motifs.append(f"écart maturité {mat_diff:.1f} an(s)")

    if is_callable(target.type_call) and is_callable(bond.type_call):
        motifs.append("structure callable comparable")
    if has_esg_label(target.label_esg) and has_esg_label(bond.label_esg):
        motifs.append(f"label ESG ({bond.label_esg})")

    return score, notch_diff, mat_diff, " ; ".join(motifs)


def select_comparable_panel(
    target: TargetBond,
    market_bonds: list[MarketBond],
    max_panel_size: int = 6,
    max_bid_ask_bps: float = 20.0,
) -> tuple[NiveauComplexite, list[ScoredComparable], list[ScoredComparable], list[str]]:
    """Constitue le panel optimal d'obligations comparables et détermine la complexité du cas.

    Retourne :
        (niveau_complexite, panel_retenu, obligations_ecartees, avertissements)
    """
    avertissements: list[str] = []
    ecartees: list[ScoredComparable] = []
    eligibles: list[MarketBond] = []

    # Étape A : Filtres durs (devise, type de taux, liquidité minimale)
    for bond in market_bonds:
        if normalize_text(bond.devise) != normalize_text(target.devise):
            ecartees.append(
                ScoredComparable(
                    bond=bond,
                    retenue_dans_panel=False,
                    score_similarite=0.0,
                    motif_selection_exclusion=f"Devise différente ({bond.devise} != {target.devise})",
                )
            )
            continue

        if normalize_coupon_type(bond.type_taux) != normalize_coupon_type(target.type_taux):
            ecartees.append(
                ScoredComparable(
                    bond=bond,
                    retenue_dans_panel=False,
                    score_similarite=0.0,
                    motif_selection_exclusion=f"Type de taux différent ({bond.type_taux} != {target.type_taux})",
                )
            )
            continue

        if bond.bid_ask_spread_bps > max_bid_ask_bps:
            ecartees.append(
                ScoredComparable(
                    bond=bond,
                    retenue_dans_panel=False,
                    score_similarite=0.0,
                    motif_selection_exclusion=(
                        f"Illiquidité excessive (bid-ask {bond.bid_ask_spread_bps:.1f} bps "
                        f"> seuil {max_bid_ask_bps:.0f} bps)"
                    ),
                )
            )
            continue

        eligibles.append(bond)

    # Étape B : Détection d'outliers par secteur (pour protéger le panel d'une anomalie de marché)
    by_sector: dict[str, list[MarketBond]] = {}
    for b in eligibles:
        by_sector.setdefault(normalize_text(b.secteur), []).append(b)

    outlier_isins: set[str] = set()
    for sector_bonds in by_sector.values():
        outlier_isins.update(_detect_spread_outliers(sector_bonds))

    scored_candidates: list[ScoredComparable] = []
    for bond in eligibles:
        score, notch_diff, mat_diff, motif = compute_similarity_score(target, bond)
        if bond.isin in outlier_isins:
            ecartees.append(
                ScoredComparable(
                    bond=bond,
                    retenue_dans_panel=False,
                    score_similarite=score,
                    ecart_notches=notch_diff,
                    ecart_maturite_annees=mat_diff,
                    motif_selection_exclusion=(
                        f"Outlier statistique de Z-spread ({bond.z_spread_bps:.1f} bps) "
                        "écarté pour préserver la robustesse du panel"
                    ),
                )
            )
            continue

        scored_candidates.append(
            ScoredComparable(
                bond=bond,
                retenue_dans_panel=False,
                score_similarite=score,
                ecart_notches=notch_diff,
                ecart_maturite_annees=mat_diff,
                z_spread_ajuste_bps=bond.z_spread_bps,
                motif_selection_exclusion=motif,
            )
        )

    if not scored_candidates:
        raise ValueError(
            "Aucune obligation éligible trouvée dans l'univers de marché pour ces critères."
        )

    # Étape C : Identifier les points propres à l'émetteur (même rang de séniorité & structure call)
    target_sen_rank = SENIORITY_ORDER.get(normalize_text(target.seniorite), 3)
    issuer_curve_points = [
        c
        for c in scored_candidates
        if normalize_text(c.bond.emetteur) == normalize_text(target.emetteur)
        and SENIORITY_ORDER.get(normalize_text(c.bond.seniorite), 3) == target_sen_rank
        and (is_callable(c.bond.type_call) == is_callable(target.type_call))
    ]
    issuer_mats = [c.bond.maturite_annees for c in issuer_curve_points]
    issuer_brackets_target = (
        len(issuer_mats) >= 2
        and min(issuer_mats) <= target.maturite_annees <= max(issuer_mats)
    )

    # Comparables directs (même secteur, même rang de séniorité, rating à <= 2 crans)
    direct_peers = [
        c
        for c in scored_candidates
        if normalize_text(c.bond.secteur) == normalize_text(target.secteur)
        and SENIORITY_ORDER.get(normalize_text(c.bond.seniorite), 3) == target_sen_rank
        and c.ecart_notches <= 2
    ]

    # Vérifier si la cible possède des attributs rares/spécifiques mal couverts
    atypical_call = is_callable(target.type_call)
    atypical_esg = has_esg_label(target.label_esg)
    matching_call_peers = [
        c for c in direct_peers if is_callable(c.bond.type_call) == atypical_call
    ]

    # Étape D : Classification SIMPLE / INTERMEDIAIRE / COMPLEXE et sélection finale
    if len(issuer_curve_points) >= 3 and issuer_brackets_target:
        niveau: NiveauComplexite = "SIMPLE"
        # On privilégie les points propres de l'émetteur triés par proximité de maturité
        selected = sorted(
            issuer_curve_points,
            key=lambda c: c.ecart_maturite_annees,
        )[:max_panel_size]

    elif (
        len(direct_peers) >= 3
        and (not atypical_call or len(matching_call_peers) >= 2)
    ):
        niveau = "INTERMEDIAIRE"
        selected = sorted(
            direct_peers,
            key=lambda c: c.score_similarite,
            reverse=True,
        )[:max_panel_size]
        if len(issuer_curve_points) == 0:
            avertissements.append(
                "Aucun point propre de l'émetteur disponible : estimation appuyée sur les pairs sectoriels directs."
            )

    else:
        niveau = "COMPLEXE"
        # Élargissement contrôlé : on garde les meilleurs candidats de tout l'univers (score >= 0.40)
        broad_candidates = [c for c in scored_candidates if c.score_similarite >= 0.40]
        if len(broad_candidates) < 2:
            broad_candidates = sorted(
                scored_candidates, key=lambda c: c.score_similarite, reverse=True
            )[:3]
        selected = sorted(
            broad_candidates,
            key=lambda c: c.score_similarite,
            reverse=True,
        )[: min(max_panel_size, 5)]

        if len(issuer_curve_points) == 0:
            avertissements.append(
                "Cas complexe : aucun point de courbe propre pour l'émetteur cible."
            )
        if len(direct_peers) < 3:
            avertissements.append(
                f"Univers direct étroit ({len(direct_peers)} pair(s) strict(s)) : "
                "élargissement contrôlé aux secteurs/ratings voisins avec ajustements explicites."
            )
        if atypical_call:
            avertissements.append(
                f"Structure d'option spécifique détectée ({target.type_call}) : "
                "ajustement de prime de call appliqué sur les comparables bullet."
            )
        if atypical_esg:
            avertissements.append(
                f"Label ESG spécifique détecté ({target.label_esg}) : "
                "ajustement greenium documenté appliqué sur les comparables conventionnels."
            )

    selected_isins = {c.bond.isin for c in selected}
    for c in selected:
        c.retenue_dans_panel = True

    for c in scored_candidates:
        if c.bond.isin not in selected_isins:
            c.retenue_dans_panel = False
            c.motif_selection_exclusion = (
                f"Score inférieur ou hors périmètre {niveau} "
                f"(score={c.score_similarite:.2f} ; {c.motif_selection_exclusion})"
            )
            ecartees.append(c)

    # Trier les écartées par score décroissant pour faciliter la revue par l'agent contradictoire
    ecartees.sort(key=lambda c: c.score_similarite, reverse=True)

    return niveau, selected, ecartees, avertissements
