"""Interpolation sur la courbe swap EUR 6M et calcul du Yield obligataire.

Dans cette approche obligataire, la courbe swap EUR 6M est considérée
comme la courbe des taux sans risque de référence :
    Yield estimé (%) = Taux Swap EUR 6M interpolé (%) + Z-spread estimé (bps) / 100
"""

from __future__ import annotations

from dataclasses import dataclass

from pricing.models import SwapCurvePoint


@dataclass
class SwapInterpolationResult:
    """Résultat traçable d'une interpolation sur la courbe swap EUR 6M."""

    maturite_cible_annees: float
    taux_swap_pct: float
    est_extrapole: bool
    methode: str
    borne_basse: tuple[float, float]
    borne_haute: tuple[float, float]


def interpolate_swap_rate(
    swap_curve: list[SwapCurvePoint],
    maturite_annees: float,
) -> SwapInterpolationResult:
    """Interpole linéairement le taux swap EUR 6M à une maturité donnée (en années).

    - Si la maturité coïncide exactement avec un pilier de la courbe, retourne sa valeur exacte.
    - Si la maturité est comprise entre deux piliers [T1, T2], applique une interpolation linéaire :
          r(T) = r1 + (r2 - r1) * (T - T1) / (T2 - T1)
    - Si la maturité est hors bornes (< T_min ou > T_max), applique une extrapolation plate
      (conservative) et active le drapeau `est_extrapole = True` pour avertir le gérant
      et l'agent contradictoire.
    """
    if not swap_curve:
        raise ValueError("La courbe swap EUR 6M est vide : impossible de calculer le taux sans risque.")
    if maturite_annees <= 0:
        raise ValueError(f"La maturité doit être strictement positive (reçu : {maturite_annees}).")

    points = sorted(swap_curve, key=lambda p: p.maturite_annees)

    # Cas 1 : maturité inférieure ou égale au premier pilier
    if maturite_annees <= points[0].maturite_annees:
        p0 = points[0]
        extrapole = maturite_annees < p0.maturite_annees
        return SwapInterpolationResult(
            maturite_cible_annees=maturite_annees,
            taux_swap_pct=p0.taux_swap_pct,
            est_extrapole=extrapole,
            methode="EXTRAPOLATION_PLATE_BORNE_INF" if extrapole else "PILIER_EXACT",
            borne_basse=(p0.maturite_annees, p0.taux_swap_pct),
            borne_haute=(p0.maturite_annees, p0.taux_swap_pct),
        )

    # Cas 2 : maturité supérieure ou égale au dernier pilier
    if maturite_annees >= points[-1].maturite_annees:
        pn = points[-1]
        extrapole = maturite_annees > pn.maturite_annees
        return SwapInterpolationResult(
            maturite_cible_annees=maturite_annees,
            taux_swap_pct=pn.taux_swap_pct,
            est_extrapole=extrapole,
            methode="EXTRAPOLATION_PLATE_BORNE_SUP" if extrapole else "PILIER_EXACT",
            borne_basse=(pn.maturite_annees, pn.taux_swap_pct),
            borne_haute=(pn.maturite_annees, pn.taux_swap_pct),
        )

    # Cas 3 : interpolation linéaire entre deux piliers encadrants
    for i in range(len(points) - 1):
        p1 = points[i]
        p2 = points[i + 1]
        if p1.maturite_annees <= maturite_annees <= p2.maturite_annees:
            if abs(maturite_annees - p1.maturite_annees) < 1e-9:
                return SwapInterpolationResult(
                    maturite_cible_annees=maturite_annees,
                    taux_swap_pct=p1.taux_swap_pct,
                    est_extrapole=False,
                    methode="PILIER_EXACT",
                    borne_basse=(p1.maturite_annees, p1.taux_swap_pct),
                    borne_haute=(p1.maturite_annees, p1.taux_swap_pct),
                )
            if abs(maturite_annees - p2.maturite_annees) < 1e-9:
                return SwapInterpolationResult(
                    maturite_cible_annees=maturite_annees,
                    taux_swap_pct=p2.taux_swap_pct,
                    est_extrapole=False,
                    methode="PILIER_EXACT",
                    borne_basse=(p2.maturite_annees, p2.taux_swap_pct),
                    borne_haute=(p2.maturite_annees, p2.taux_swap_pct),
                )

            poids = (maturite_annees - p1.maturite_annees) / (p2.maturite_annees - p1.maturite_annees)
            taux = p1.taux_swap_pct + poids * (p2.taux_swap_pct - p1.taux_swap_pct)
            return SwapInterpolationResult(
                maturite_cible_annees=maturite_annees,
                taux_swap_pct=taux,
                est_extrapole=False,
                methode="INTERPOLATION_LINEAIRE",
                borne_basse=(p1.maturite_annees, p1.taux_swap_pct),
                borne_haute=(p2.maturite_annees, p2.taux_swap_pct),
            )

    raise RuntimeError("Erreur inattendue lors de l'interpolation sur la courbe swap EUR 6M.")


def compute_yield_from_z_spread(taux_swap_pct: float, z_spread_bps: float) -> float:
    """Calcule le yield obligataire (%) à partir du taux swap EUR 6M (%) et du Z-spread (bps).

    Rappel convention finance obligataire : 1 % = 100 points de base (bps).
    """
    return taux_swap_pct + (z_spread_bps / 100.0)


def evaluate_primary_attractiveness(
    z_spread_fair_value_bps: float,
    yield_fair_value_pct: float,
    z_spread_propose_bps: float | None = None,
    yield_propose_pct: float | None = None,
    seuil_concession_bps: float = 5.0,
) -> dict[str, object] | None:
    """Compare la Fair Value estimée au prix/taux proposé sur le marché primaire.

    En gestion obligataire (investisseur acheteur) :
    - Si le Z-spread proposé (ou le Yield proposé) est SUPÉRIEUR à la Fair Value,
      l'émission offre une prime d'émission (New Issue Premium) : elle est ATTRACTIVE.
    - S'il est très proche (± seuil_concession_bps), elle est AU PRIX DE MARCHÉ (FAIR).
    - S'il est inférieur, elle est CHÈRE (PEU ATTRACTIVE).
    """
    if z_spread_propose_bps is None and yield_propose_pct is None:
        return None

    ecart_bps: float
    base_comparaison: str
    if z_spread_propose_bps is not None:
        ecart_bps = z_spread_propose_bps - z_spread_fair_value_bps
        base_comparaison = "Z-spread (bps)"
    else:
        assert yield_propose_pct is not None
        ecart_bps = (yield_propose_pct - yield_fair_value_pct) * 100.0
        base_comparaison = "Yield converti en bps"

    if ecart_bps >= seuil_concession_bps:
        verdict = "ATTRACTIVE"
        commentaire = (
            f"Prime d'émission favorable de +{ecart_bps:.1f} bps par rapport à la Fair Value "
            f"(comparaison sur {base_comparaison})."
        )
    elif ecart_bps <= -seuil_concession_bps:
        verdict = "CHERE"
        commentaire = (
            f"Décote défavorable de {ecart_bps:.1f} bps sous la Fair Value : "
            f"émission chère au regard du marché secondaire."
        )
    else:
        verdict = "AU_PRIX_MARCHE"
        commentaire = (
            f"Écart limité ({ecart_bps:+.1f} bps) : niveau primaire aligné sur la Fair Value."
        )

    return {
        "verdict_attractivite": verdict,
        "ecart_vs_fair_value_bps": round(ecart_bps, 2),
        "base_comparaison": base_comparaison,
        "commentaire": commentaire,
    }
