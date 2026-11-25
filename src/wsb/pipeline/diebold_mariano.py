"""Test de Diebold-Mariano HAC et correction FDR de Benjamini-Hochberg (#142).

Méthode (déterministe, sans LLM) :
- **Série des différences de perte** : pour chaque `valid_time` commun à A et B, `d_t` = perte
  moyenne de A à cet instant moins perte moyenne de B (plusieurs runs ou stations peuvent
  partager un instant). Pertes : absolue `|e|` et quadratique `e²`. `d̄ < 0` = A meilleur.
- **Grille régulière** de pas médian, comme le bootstrap (#141) : un retard `k` couvre toujours
  `k * pas` de temps réel ; les créneaux vides n'entrent dans aucune autocovariance.
- **Variance HAC de Newey-West** (noyau de Bartlett, toujours positive sur une série complète) :
  `V = (g_0 + 2 Σ_{k=1..M} (1 - k/(M+1)) g_k) / n`, `g_k` = autocovariance au retard `k`
  (dénominateur `n`, paires de créneaux observés).
- **Troncature `M` justifiée par l'échéance** : une prévision à `h` pas d'avance a des erreurs
  au plus MA(h-1) si elle est optimale (Diebold et Mariano 1995). Une tranche d'échéance
  mélange des runs dont les prévisions couvrent jusqu'à sa borne haute, donc
  `h = ⌈borne haute / pas⌉`. On prend le maximum de `h - 1`, du plancher de 24 h (cycle
  diurne, persistance des régimes, comme le bootstrap), de la règle de Newey et West (1994)
  `⌊4 (n/100)^(2/9)⌋` et de la bande « plug-in » AR(1) d'Andrews (1991) estimée sur `d`.
  Tronquer trop court sous-estime la variance (sur-rejet, mesuré à 9 % au lieu de 5 % pour
  une AR(1) horaire de φ = 0,95 avec 24 h seulement) ; tronquer plus long est prudent.
- **Correction de Harvey, Leybourne et Newbold (1997)** pour petit échantillon :
  `DM* = DM √((n + 1 - 2h + h(h-1)/n) / n)` avec `h = M + 1`, comparée à une loi de Student à
  `n - 1` degrés de liberté. p-valeur bilatérale.
- **Benjamini-Hochberg (1995)** : p-valeurs ajustées (« q-valeurs » au sens BH, monotones,
  plafonnées à 1) sur une famille de comparaisons, ici toutes les paires d'une même cellule.
- **Données insuffisantes** : moins de `N_MIN` paires pour A ou B, ou moins de
  `BLOCS_MIN * (M + 1)` créneaux observés, facteur HLN non positif, ou différence constante
  non nulle (variance nulle, statistique infinie) → `insufficient_data`.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import numpy as np
from scipy import stats  # type: ignore[import-untyped]

from wsb.pipeline import bootstrap as bs

ALGORITHME = "diebold-mariano-hac-1"
N_MIN = bs.N_MIN
BLOCS_MIN = bs.BLOCS_MIN
PLANCHER_TRONCATURE = timedelta(hours=24)
SEUIL = 0.05
RHO_MAX = 0.97  # au-delà, la bande d'Andrews explose ; la série est quasi non stationnaire

Perte = Literal["absolue", "quadratique"]
Statut = Literal["ok", "insufficient_data"]


@dataclass(frozen=True)
class ResultatDM:
    """Test DM-HLN de `perte_A - perte_B` ; `d_moyen < 0` = A meilleur."""

    statut: Statut
    perte: Perte
    n_a: int
    n_b: int
    n_instants: int
    troncature: int | None
    d_moyen: float | None = None
    statistique: float | None = None
    p_valeur: float | None = None


def _perte(e: bs.Tableau, perte: Perte) -> bs.Tableau:
    return np.abs(e) if perte == "absolue" else e * e


def _pertes_par_instant(
    valid_times: Sequence[datetime], erreurs: bs.Erreurs, perte: Perte
) -> tuple[np.ndarray, bs.Tableau, bs.Tableau]:
    """Instants uniques triés, nombre de paires et perte moyenne par instant."""
    instants = bs._microsecondes(valid_times)
    e = np.asarray(erreurs, dtype=np.float64)
    if e.shape != instants.shape:
        raise ValueError("valid_time et erreurs doivent avoir la même longueur")
    if not np.all(np.isfinite(e)):
        raise ValueError("les erreurs doivent être finies")
    uniques, inverse = np.unique(instants, return_inverse=True)
    n = np.zeros(uniques.size)
    s = np.zeros(uniques.size)
    np.add.at(n, inverse, 1.0)
    np.add.at(s, inverse, _perte(e, perte))
    return uniques, n, s / n


def rho_lag1(d: Sequence[float] | bs.Tableau) -> float:
    """Autocorrélation au retard 1 sur les paires de créneaux consécutifs observés."""
    v = np.asarray(d, dtype=np.float64)
    observes = np.isfinite(v)
    if np.count_nonzero(observes) < 2:
        return 0.0
    c = np.where(observes, v - v[observes].mean(), 0.0)
    g_0 = float(c @ c)
    return float(c[1:] @ c[:-1]) / g_0 if g_0 > 0 else 0.0


def troncature_andrews(rho: float, n: int) -> int:
    """Bande « plug-in » AR(1) d'Andrews (1991), noyau de Bartlett : `S = 1,1447 (alpha n)^(1/3)`.

    `alpha = 4rho² / ((1 - rho)² (1 + rho)²)`, `rho` plafonné à `RHO_MAX` ;
    retards utiles `M = ⌈S⌉ - 1`.
    """
    r = min(abs(rho), RHO_MAX)
    if r == 0.0 or n <= 0:
        return 0
    alpha = 4.0 * r * r / ((1.0 - r) ** 2 * (1.0 + r) ** 2)
    bande = 1.1447 * float(np.cbrt(alpha * n))
    return max(0, math.ceil(bande) - 1)


def troncature(pas: timedelta, horizon: timedelta, n: int, rho: float = 0.0) -> int:
    """`M = max(⌈horizon/pas⌉ - 1, ⌈24 h/pas⌉ - 1, ⌊4 (n/100)^(2/9)⌋, Andrews(rho, n))`."""
    if pas <= timedelta(0):
        raise ValueError("le pas doit être strictement positif")
    if horizon < timedelta(0):
        raise ValueError("l'horizon doit être positif ou nul")
    par_echeance = math.ceil(horizon / pas) - 1
    par_plancher = math.ceil(PLANCHER_TRONCATURE / pas) - 1
    newey_west = math.floor(4.0 * (n / 100.0) ** (2.0 / 9.0)) if n > 0 else 0
    return max(0, par_echeance, par_plancher, newey_west, troncature_andrews(rho, n))


def variance_newey_west(d: Sequence[float] | bs.Tableau, troncature: int) -> float:
    """Variance HAC (Bartlett) de la moyenne d'une série ; NaN = créneau vide.

    `g_k = (1/n) Σ (d_t - d̄)(d_{t+k} - d̄)` sur les paires de créneaux tous deux observés,
    `n` = nombre de créneaux observés. Sur une série complète, identique à statsmodels
    (`cov_type="HAC"`, `use_correction=False`).
    """
    v = np.asarray(d, dtype=np.float64)
    if troncature < 0:
        raise ValueError("la troncature doit être positive ou nulle")
    observes = np.isfinite(v)
    n = int(np.count_nonzero(observes))
    if n < 2:
        raise ValueError("au moins deux valeurs observées sont nécessaires")
    centree = np.where(observes, v - v[observes].mean(), 0.0)  # vide → 0 : hors des sommes
    s = float(centree @ centree)
    for k in range(1, min(troncature, v.size - 1) + 1):
        s += 2.0 * (1.0 - k / (troncature + 1)) * float(centree[k:] @ centree[:-k])
    return s / n / n


def facteur_hln(n: int, h: int) -> float:
    """`√((n + 1 - 2h + h(h-1)/n) / n)` ; NaN si l'argument n'est pas positif."""
    arg = (n + 1 - 2 * h + h * (h - 1) / n) / n
    return math.sqrt(arg) if arg > 0 else math.nan


def statistique_dm(d: Sequence[float] | bs.Tableau, troncature: int) -> tuple[float, float]:
    """`(DM*, p)` : DM HAC corrigé HLN (`h = M + 1`), p bilatérale Student à `n - 1` ddl."""
    v = np.asarray(d, dtype=np.float64)
    n = int(np.count_nonzero(np.isfinite(v)))
    d_moyen = float(np.nanmean(v))
    facteur = facteur_hln(n, troncature + 1)
    if math.isnan(facteur):
        raise ValueError("échantillon trop court pour la troncature (facteur HLN non défini)")
    variance = variance_newey_west(v, troncature)
    if variance <= 0.0:
        if d_moyen == 0.0:
            return 0.0, 1.0  # prévisions de perte identiques : aucune différence
        return math.copysign(math.inf, d_moyen), 0.0
    dm = d_moyen / math.sqrt(variance) * facteur
    p = float(2.0 * stats.t.sf(abs(dm), df=n - 1))
    return dm, min(1.0, p)


def diebold_mariano(
    valid_times_a: Sequence[datetime],
    erreurs_a: bs.Erreurs,
    valid_times_b: Sequence[datetime],
    erreurs_b: bs.Erreurs,
    *,
    horizon: timedelta,
    perte: Perte = "absolue",
    n_min: int = N_MIN,
) -> ResultatDM:
    """Test DM-HLN de `perte(A) - perte(B)` sur les `valid_time` communs.

    `horizon` : borne haute de l'échéance de la cellule (fixe la troncature HAC).
    """
    inst_a, n_a, l_a = _pertes_par_instant(valid_times_a, erreurs_a, perte)
    inst_b, n_b, l_b = _pertes_par_instant(valid_times_b, erreurs_b, perte)
    communs, ia, ib = np.intersect1d(inst_a, inst_b, assume_unique=True, return_indices=True)
    paires_a, paires_b = int(n_a[ia].sum()), int(n_b[ib].sum())

    def insuffisant(m: int | None = None) -> ResultatDM:
        return ResultatDM("insufficient_data", perte, paires_a, paires_b, communs.size, m)

    if min(paires_a, paires_b) < n_min or communs.size < 2:
        return insuffisant()
    pas_us = int(np.median(np.diff(communs)))
    creneaux = (communs - communs[0]) // pas_us
    taille = int(creneaux[-1]) + 1
    if taille > bs._GRILLE_MAX:
        return insuffisant()
    somme = np.zeros(taille)
    compte = np.zeros(taille)
    np.add.at(somme, creneaux, l_a[ia] - l_b[ib])
    np.add.at(compte, creneaux, 1.0)
    with np.errstate(invalid="ignore", divide="ignore"):
        d = somme / compte  # créneau vide → NaN
    n = int(np.count_nonzero(compte))
    m = troncature(timedelta(microseconds=pas_us), horizon, n, rho_lag1(d))
    if n < BLOCS_MIN * (m + 1) or math.isnan(facteur_hln(n, m + 1)):
        return insuffisant(m)
    if variance_newey_west(d, m) <= 0.0 and float(np.nanmean(d)) != 0.0:
        return insuffisant(m)  # d constant non nul : p = 0 dégénéré, fausserait BH
    dm, p = statistique_dm(d, m)
    return ResultatDM(
        "ok",
        perte,
        paires_a,
        paires_b,
        communs.size,
        m,
        d_moyen=float(np.nanmean(d)),
        statistique=dm,
        p_valeur=p,
    )


def benjamini_hochberg(p_valeurs: Sequence[float]) -> list[float]:
    """p-valeurs ajustées BH (1995), dans l'ordre d'entrée : `min_{j≥i} m p_(j) / j`, ≤ 1."""
    p = np.asarray(p_valeurs, dtype=np.float64)
    if p.ndim != 1:
        raise ValueError("une liste de p-valeurs est attendue")
    if p.size == 0:
        return []
    if not np.all((p >= 0.0) & (p <= 1.0)):
        raise ValueError("les p-valeurs doivent être dans [0, 1]")
    m = p.size
    ordre = np.argsort(p, kind="stable")
    ajustees = p[ordre] * m / np.arange(1, m + 1)
    ajustees = np.minimum(1.0, np.minimum.accumulate(ajustees[::-1])[::-1])
    sortie = np.empty(m)
    sortie[ordre] = ajustees
    return [float(x) for x in sortie]
