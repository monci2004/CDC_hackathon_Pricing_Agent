"""Moteur déterministe d'estimation du Z-spread, du Yield et de la résilience (Cas d'usage #3).

Principe d'architecture (faisabilité + zéro hallucination + frugalité tokens) :
- 100 % des calculs mathématiques sont réalisés ici en Python pur et reproductible.
- Trois méthodes graduées selon le niveau de complexité détecté :
    1. SIMPLE        : Interpolation linéaire directe sur la courbe propre de l'émetteur.
    2. INTERMEDIAIRE : Moyenne pondérée des comparables ajustée de la pente de maturité.
    3. COMPLEXE      : Élargissement contrôlé + ajustements crédit explicites
                       (rating, séniorité, prime de call, greenium ESG) et pondération.
- Un test de résilience Leave-One-Out (retrait successif de chaque obligation du panel)
  mesure la stabilité de l'estimation face à une perte d'information.
"""

from __future__ import annotations

from statistics import stdev

from pricing.models import (
    MarketBond,
    NiveauComplexite,
    PricingResult,
    ResilienceReport,
    ScoredComparable,
    SwapCurvePoint,
    TargetBond,
)
from pricing.panel_selector import (
    SENIORITY_ORDER,
    has_esg_label,
    is_callable,
    normalize_text,
    rating_to_notch,
    select_comparable_panel,
)
from pricing.swap_curve import (
    compute_yield_from_z_spread,
    evaluate_primary_attractiveness,
    interpolate_swap_rate,
)

# ---------------------------------------------------------------------------
# Paramètres d'ajustement transparents (en bps) pour le CAS COMPLEXE
# (Calibrés de manière prudente pour le marché crédit EUR ; auditables et modifiables)
# ---------------------------------------------------------------------------
BPS_PER_NOTCH_IG = 14.0        # ~14 bps par cran de rating en Investment Grade (AAA à BBB-)
BPS_PER_NOTCH_HY = 35.0        # ~35 bps par cran au-delà de BBB- (crossover / High Yield)
BPS_PER_SENIORITY_STEP = 30.0  # ~30 bps par niveau de subordination (ex. Senior -> Tier 2)
CALL_OPTION_PREMIUM_BPS = 12.0 # Prime de call estimée pour une structure callable vs bullet
ESG_GREENIUM_BPS = -3.0        # Léger greenium observé sur les émissions Green/ESG en EUR
DEFAULT_MATURITY_SLOPE_BPS_PER_YEAR = 6.5  # Pente crédit par défaut (bps / an) si non estimable


def _compute_rating_adjustment_bps(target_rating: str, comp_rating: str) -> float:
    """Ajustement en bps pour ramener le spread d'un comparable au rating de la cible.

    Si la cible est plus risquée que le comparable (notch_target > notch_comp),
    l'ajustement est POSITIF (le spread doit être plus élevé).
    """
    n_target = rating_to_notch(target_rating)
    n_comp = rating_to_notch(comp_rating)
    if n_target == n_comp:
        return 0.0

    step = 1 if n_target > n_comp else -1
    total_adj = 0.0
    current = n_comp
    while current != n_target:
        next_notch = current + step
        # Si on traverse la frontière BBB- (10) <-> BB+ (11) ou si on est en HY
        if max(current, next_notch) >= 11:
            total_adj += step * BPS_PER_NOTCH_HY
        else:
            total_adj += step * BPS_PER_NOTCH_IG
        current = next_notch
    return total_adj


def _compute_seniority_adjustment_bps(target_seniority: str, comp_seniority: str) -> float:
    """Ajustement en bps si le comparable n'a pas le même rang de séniorité."""
    s_target = SENIORITY_ORDER.get(normalize_text(target_seniority), 3)
    s_comp = SENIORITY_ORDER.get(normalize_text(comp_seniority), 3)
    return (s_target - s_comp) * BPS_PER_SENIORITY_STEP


def _compute_structure_adjustments_bps(target: TargetBond, comp: MarketBond) -> tuple[float, float]:
    """Calcule séparément l'ajustement Call (bps) et l'ajustement ESG/Greenium (bps)."""
    t_call = is_callable(target.type_call)
    c_call = is_callable(comp.type_call)
    if t_call and not c_call:
        call_adj = CALL_OPTION_PREMIUM_BPS
    elif not t_call and c_call:
        call_adj = -CALL_OPTION_PREMIUM_BPS
    else:
        call_adj = 0.0

    t_esg = has_esg_label(target.label_esg)
    c_esg = has_esg_label(comp.label_esg)
    if t_esg and not c_esg:
        esg_adj = ESG_GREENIUM_BPS
    elif not t_esg and c_esg:
        esg_adj = -ESG_GREENIUM_BPS
    else:
        esg_adj = 0.0

    return call_adj, esg_adj


def _estimate_maturity_slope_bps_per_year(panel: list[ScoredComparable]) -> float:
    """Estime la pente locale de spread (bps/an) par régression linéaire pondérée sur le panel.

    Borne la pente dans [0, 18] bps/an pour éviter tout comportement aberrant si les
    maturités du panel sont très proches les unes des autres.
    """
    if len(panel) < 2:
        return DEFAULT_MATURITY_SLOPE_BPS_PER_YEAR

    mats = [c.bond.maturite_annees for c in panel]
    if (max(mats) - min(mats)) < 1.5:
        return DEFAULT_MATURITY_SLOPE_BPS_PER_YEAR

    weights = [max(c.score_similarite, 0.05) for c in panel]
    w_sum = sum(weights)
    mean_x = sum(w * c.bond.maturite_annees for w, c in zip(weights, panel)) / w_sum
    mean_y = sum(w * c.z_spread_ajuste_bps for w, c in zip(weights, panel)) / w_sum

    cov_xy = sum(
        w * (c.bond.maturite_annees - mean_x) * (c.z_spread_ajuste_bps - mean_y)
        for w, c in zip(weights, panel)
    )
    var_x = sum(
        w * ((c.bond.maturite_annees - mean_x) ** 2)
        for w, c in zip(weights, panel)
    )

    if var_x < 1e-6:
        return DEFAULT_MATURITY_SLOPE_BPS_PER_YEAR

    slope = cov_xy / var_x
    # Sur un petit panel complexe, une pente négative traduit du bruit de sélection :
    # on retombe alors sur la pente crédit standard prudente.
    if slope < 0.5:
        return DEFAULT_MATURITY_SLOPE_BPS_PER_YEAR
    return min(18.0, slope)


def _estimate_z_spread_from_panel(
    target: TargetBond,
    niveau: NiveauComplexite,
    panel: list[ScoredComparable],
) -> tuple[float, str, dict[str, float]]:
    """Estime le Z-spread (bps) à partir d'un panel donné, en renseignant poids et ajustements."""
    if not panel:
        raise ValueError("Impossible d'estimer le Z-spread : le panel comparable est vide.")

    # ------------------------------------------------------------------
    # CAS SIMPLE : Interpolation linéaire directe sur la courbe émetteur
    # ------------------------------------------------------------------
    if niveau == "SIMPLE":
        sorted_pts = sorted(panel, key=lambda c: c.bond.maturite_annees)
        low = None
        high = None
        for c in sorted_pts:
            if c.bond.maturite_annees <= target.maturite_annees:
                low = c
            if c.bond.maturite_annees >= target.maturite_annees and high is None:
                high = c

        for c in panel:
            c.poids_pricing = 0.0
            c.ajustement_individuel_bps = 0.0
            c.z_spread_ajuste_bps = c.bond.z_spread_bps

        if low is not None and high is not None:
            if low.bond.isin == high.bond.isin or abs(high.bond.maturite_annees - low.bond.maturite_annees) < 1e-9:
                low.poids_pricing = 1.0
                return (
                    low.bond.z_spread_bps,
                    "Interpolation directe sur point exact de la courbe émetteur",
                    {"pente_maturite_bps": 0.0},
                )

            alpha = (target.maturite_annees - low.bond.maturite_annees) / (
                high.bond.maturite_annees - low.bond.maturite_annees
            )
            low.poids_pricing = 1.0 - alpha
            high.poids_pricing = alpha
            z_est = (1.0 - alpha) * low.bond.z_spread_bps + alpha * high.bond.z_spread_bps
            return (
                z_est,
                (
                    f"Interpolation linéaire sur la courbe propre de {target.emetteur} "
                    f"entre {low.bond.maturite_annees:.1f} ans ({low.bond.z_spread_bps:.1f} bps) "
                    f"et {high.bond.maturite_annees:.1f} ans ({high.bond.z_spread_bps:.1f} bps)"
                ),
                {"interpolation_courbe_emetteur_bps": 0.0},
            )

    # ------------------------------------------------------------------
    # CAS INTERMÉDIAIRE & COMPLEXE : Ajustements explicites + pondération
    # ------------------------------------------------------------------
    # 1) Poids normalisés proportionnels au carré du score de similarité
    raw_weights = [max(c.score_similarite, 0.05) ** 2 for c in panel]
    total_w = sum(raw_weights)
    for c, rw in zip(panel, raw_weights):
        c.poids_pricing = rw / total_w

    # 2) Ajustements crédit (rating, séniorité, call, ESG) par comparable
    weighted_rating_adj = 0.0
    weighted_sen_adj = 0.0
    weighted_call_adj = 0.0
    weighted_esg_adj = 0.0

    for c in panel:
        r_adj = _compute_rating_adjustment_bps(target.rating, c.bond.rating)
        s_adj = _compute_seniority_adjustment_bps(target.seniorite, c.bond.seniorite)
        call_adj, esg_adj = _compute_structure_adjustments_bps(target, c.bond)

        # En cas INTERMÉDIAIRE, les pairs sont déjà très proches ; on garde rating + maturité
        # En cas COMPLEXE, on active également les ajustements séniorité, call et ESG
        if niveau == "INTERMEDIAIRE":
            credit_adj = r_adj
            weighted_rating_adj += c.poids_pricing * r_adj
        else:
            credit_adj = r_adj + s_adj + call_adj + esg_adj
            weighted_rating_adj += c.poids_pricing * r_adj
            weighted_sen_adj += c.poids_pricing * s_adj
            weighted_call_adj += c.poids_pricing * call_adj
            weighted_esg_adj += c.poids_pricing * esg_adj

        c.z_spread_ajuste_bps = c.bond.z_spread_bps + credit_adj

    # 3) Ajustement de maturité via la pente locale de spread (bps/an)
    slope = _estimate_maturity_slope_bps_per_year(panel)
    weighted_mat_adj = 0.0
    for c in panel:
        mat_adj = slope * (target.maturite_annees - c.bond.maturite_annees)
        c.ajustement_individuel_bps = (c.z_spread_ajuste_bps - c.bond.z_spread_bps) + mat_adj
        c.z_spread_ajuste_bps = c.z_spread_ajuste_bps + mat_adj
        weighted_mat_adj += c.poids_pricing * mat_adj

    z_est = sum(c.poids_pricing * c.z_spread_ajuste_bps for c in panel)

    ajustements = {
        "ajustement_rating_bps": weighted_rating_adj,
        "ajustement_maturite_bps": weighted_mat_adj,
    }
    if niveau == "COMPLEXE":
        ajustements["ajustement_seniorite_bps"] = weighted_sen_adj
        ajustements["ajustement_call_bps"] = weighted_call_adj
        ajustements["ajustement_esg_greenium_bps"] = weighted_esg_adj

    if niveau == "INTERMEDIAIRE":
        methode = (
            f"Moyenne pondérée par similarité sur {len(panel)} comparables directs "
            f"avec ajustement rating et pente maturité ({slope:.1f} bps/an)"
        )
    else:
        methode = (
            f"Approche graduée cas complexe ({len(panel)} comparables élargis) "
            f"avec ajustements explicites (rating, maturité {slope:.1f} bps/an, séniorité, call, ESG)"
        )

    return z_est, methode, ajustements


def run_resilience_check(
    target: TargetBond,
    niveau: NiveauComplexite,
    panel: list[ScoredComparable],
    z_spread_ref_bps: float,
    seuil_stabilite_bps: float = 12.0,
) -> ResilienceReport:
    """Teste la robustesse du pricing par retrait successif (Leave-One-Out).

    Simule la perte d'une information de marché : pour chaque obligation du panel,
    on recalcule le Z-spread sans elle et on mesure l'écart maximal obtenu.
    """
    if len(panel) < 2:
        return ResilienceReport(
            z_spread_reference_bps=round(z_spread_ref_bps, 2),
            min_z_spread_loo_bps=round(z_spread_ref_bps, 2),
            max_z_spread_loo_bps=round(z_spread_ref_bps, 2),
            max_ecart_bps=0.0,
            obligation_la_plus_influente=panel[0].bond.isin if panel else None,
            scenarios_loo=[],
            est_stable=False,
        )

    scenarios: list[dict[str, object]] = []
    max_ecart = -1.0
    most_influential: str | None = None
    loo_values: list[float] = []

    for idx, dropped in enumerate(panel):
        # Créer des copies légères pour ne pas altérer les poids/ajustements du panel principal
        subset = [
            ScoredComparable(
                bond=c.bond,
                retenue_dans_panel=True,
                score_similarite=c.score_similarite,
                ecart_notches=c.ecart_notches,
                ecart_maturite_annees=c.ecart_maturite_annees,
                z_spread_ajuste_bps=c.bond.z_spread_bps,
                motif_selection_exclusion=c.motif_selection_exclusion,
            )
            for j, c in enumerate(panel)
            if j != idx
        ]
        # En cas simple, si le retrait casse l'encadrement, on passe proprement en pondération
        sub_niveau: NiveauComplexite = niveau
        if niveau == "SIMPLE":
            mats = [c.bond.maturite_annees for c in subset]
            if not (min(mats) <= target.maturite_annees <= max(mats)):
                sub_niveau = "INTERMEDIAIRE"

        z_loo, _, _ = _estimate_z_spread_from_panel(target, sub_niveau, subset)
        ecart = abs(z_loo - z_spread_ref_bps)
        loo_values.append(z_loo)
        scenarios.append(
            {
                "isin_retire": dropped.bond.isin,
                "emetteur_retire": dropped.bond.emetteur,
                "z_spread_sans_titre_bps": round(z_loo, 2),
                "ecart_bps": round(ecart, 2),
            }
        )
        if ecart > max_ecart:
            max_ecart = ecart
            most_influential = f"{dropped.bond.isin} ({dropped.bond.emetteur})"

    return ResilienceReport(
        z_spread_reference_bps=round(z_spread_ref_bps, 2),
        min_z_spread_loo_bps=round(min(loo_values), 2),
        max_z_spread_loo_bps=round(max(loo_values), 2),
        max_ecart_bps=round(max_ecart, 2),
        obligation_la_plus_influente=most_influential,
        scenarios_loo=scenarios,
        est_stable=(max_ecart <= seuil_stabilite_bps),
    )


def price_bond(
    target: TargetBond,
    date_observation: str,
    market_bonds: list[MarketBond],
    swap_curve: list[SwapCurvePoint],
    max_panel_size: int = 6,
) -> PricingResult:
    """Point d'entrée principal du moteur financier déterministe (Cas d'usage #3).

    Enchaîne :
    1. Sélection & scoring du panel comparable + détection de complexité.
    2. Estimation du Z-spread théorique (bps) + calcul de la fourchette de confiance.
    3. Interpolation du taux sans risque sur la courbe swap EUR 6M.
    4. Calcul du Yield théorique (%) et évaluation de l'attractivité primaire (si fournie).
    5. Test de résilience Leave-One-Out.
    """
    niveau, panel_retenu, ecartees, avertissements = select_comparable_panel(
        target=target,
        market_bonds=market_bonds,
        max_panel_size=max_panel_size,
    )

    z_spread_estime, methode, ajustements = _estimate_z_spread_from_panel(
        target=target,
        niveau=niveau,
        panel=panel_retenu,
    )

    # Test de résilience Leave-One-Out
    resilience = run_resilience_check(
        target=target,
        niveau=niveau,
        panel=panel_retenu,
        z_spread_ref_bps=z_spread_estime,
    )

    # Fourchette de confiance :
    # - En CAS SIMPLE, l'incertitude provient du bid-ask des points encadrants et du test LOO
    #   (pas de la pente totale 2Y–15Y de la courbe émetteur).
    # - En CAS INTERMÉDIAIRE / COMPLEXE, elle combine la dispersion des spreads ajustés,
    #   l'écart LOO et une marge de prudence liée au niveau de complexité.
    marge_base = {"SIMPLE": 4.0, "INTERMEDIAIRE": 7.5, "COMPLEXE": 15.0}[niveau]
    if niveau == "SIMPLE":
        active_bid_asks = [c.bond.bid_ask_spread_bps for c in panel_retenu if c.poids_pricing > 0]
        bid_ask_ref = max(active_bid_asks) if active_bid_asks else 4.0
        demi_largeur = max(marge_base, bid_ask_ref, resilience.max_ecart_bps * 1.5)
    else:
        adjusted_spreads = [c.z_spread_ajuste_bps for c in panel_retenu]
        dispersion = stdev(adjusted_spreads) if len(adjusted_spreads) >= 2 else 10.0
        demi_largeur = max(marge_base, dispersion, resilience.max_ecart_bps)
    ic_bas = max(0.0, z_spread_estime - demi_largeur)
    ic_haut = z_spread_estime + demi_largeur

    # Courbe swap EUR 6M & Yield
    swap_res = interpolate_swap_rate(swap_curve, target.maturite_annees)
    if swap_res.est_extrapole:
        avertissements.append(
            f"Maturité cible ({target.maturite_annees} ans) hors bornes de la courbe swap EUR 6M : "
            f"extrapolation plate appliquée ({swap_res.methode})."
        )

    yield_estime = compute_yield_from_z_spread(swap_res.taux_swap_pct, z_spread_estime)

    # Attractivité vs niveau primaire proposé (si renseigné)
    attractivite = evaluate_primary_attractiveness(
        z_spread_fair_value_bps=z_spread_estime,
        yield_fair_value_pct=yield_estime,
        z_spread_propose_bps=target.z_spread_propose_bps,
        yield_propose_pct=target.yield_propose_pct,
    )
    if not resilience.est_stable:
        avertissements.append(
            f"Sensibilité notable au retrait d'un comparable (écart max {resilience.max_ecart_bps:.1f} bps "
            f"lors du retrait de {resilience.obligation_la_plus_influente})."
        )

    # Explication déterministe factuelle (base exacte pour l'agent IA et le mail d'audit)
    explication = (
        f"À la date d'observation du {date_observation}, l'obligation {target.emetteur} "
        f"({target.secteur}, {target.rating}, {target.seniorite}, maturité {target.maturite_annees:.1f} ans, "
        f"structure {target.type_call}, ESG={target.label_esg}) est classée en cas {niveau}. "
        f"Méthode appliquée : {methode}. "
        f"Le Z-spread théorique estimé ressort à {z_spread_estime:.1f} bps "
        f"(intervalle de confiance [{ic_bas:.1f} ; {ic_haut:.1f}] bps). "
        f"Avec un taux swap EUR 6M interpolé à {swap_res.taux_swap_pct:.3f} % ({swap_res.methode}), "
        f"le Yield Fair Value s'établit à {yield_estime:.3f} %. "
        f"Test de résilience Leave-One-Out : écart maximal de {resilience.max_ecart_bps:.1f} bps."
    )

    return PricingResult(
        date_observation=date_observation,
        target_bond=target,
        niveau_complexite=niveau,
        methode_retenue=methode,
        z_spread_estime_bps=z_spread_estime,
        z_spread_ic_bas_bps=ic_bas,
        z_spread_ic_haut_bps=ic_haut,
        taux_swap_eur6m_pct=swap_res.taux_swap_pct,
        swap_extrapole=swap_res.est_extrapole,
        yield_estime_pct=yield_estime,
        ajustements_bps=ajustements,
        panel_retenu=panel_retenu,
        obligations_ecartees=ecartees,
        resilience=resilience,
        explication_deterministe=explication,
        attractivite_primaire=attractivite,
        avertissements_techniques=avertissements,
    )
