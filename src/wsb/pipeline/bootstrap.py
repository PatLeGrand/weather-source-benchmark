"""Intervalles de confiance par bootstrap circulaire par blocs (#141).

Méthode (déterministe, sans LLM) :
- **Unité de rééchantillonnage = `valid_time`.** Les erreurs d'une cellule sont regroupées par
  `valid_time` (plusieurs runs, ou plusieurs stations, partagent un même instant) ; chaque
  instant porte `(nombre de paires, Σe, Σ|e|, Σe²)`. Rééchantillonner des instants préserve la
  corrélation entre runs et entre stations au même instant.
- **Bootstrap circulaire par blocs** (Politis et Romano 1992) : blocs de `L` instants contigus,
  départs uniformes, indices repliés modulo `n`. Choisi plutôt que le bootstrap stationnaire
  parce qu'à longueur moyenne optimale égale sa variance d'estimation est plus faible
  (Lahiri 1999 ; Nordman 2009) et qu'une longueur fixe est plus simple à documenter.
- **Longueur de bloc** : règle de Politis et White (2004), correction de Patton, Politis et
  White (2009), variante circulaire, appliquée aux séries par instant de `e`, `|e|` et `e²` ;
  on garde la plus grande, avec un plancher de 24 h converti en instants via le pas médian.
- **IC percentile** à 95 % : respecte les transformations et reste dans le domaine (MAE,
  RMSE ≥ 0). Le BCa n'est pas retenu : son accélération par jackknife n'est pas définie
  simplement pour des données dépendantes (il faudrait un jackknife par blocs).
- **Différence appariée** entre deux sources : mêmes instants tirés pour A et B, sur
  l'intersection exacte de leurs `valid_time`.
- **Données insuffisantes** : moins de `N_MIN` paires ou moins de 3 blocs d'instants →
  `insufficient_data`, aucun intervalle n'est produit.
"""

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import numpy as np
from numpy.typing import NDArray

ALGORITHME = "bootstrap-cbb-1"
NIVEAU = 0.95
N_MIN = 200
BLOCS_MIN = 3
PLANCHER_BLOC = timedelta(hours=24)
REPLICATS = 1000
GRAINE = 141
_TAILLE_LOT = 2_000_000  # éléments de la matrice de poids par lot de réplicats

Tableau = NDArray[np.float64]
Erreurs = Sequence[float] | Tableau
Statut = Literal["ok", "insufficient_data"]
StatutDifference = Literal["insufficient_data", "tied", "a_meilleur", "b_meilleur"]


@dataclass(frozen=True)
class Intervalle:
    bas: float
    haut: float

    def contient(self, valeur: float) -> bool:
        return self.bas <= valeur <= self.haut


@dataclass(frozen=True)
class IntervallesCellule:
    """IC du biais (ME), du MAE et du RMSE d'une cellule ; `None` si `insufficient_data`."""

    statut: Statut
    n: int
    n_instants: int
    bloc: int | None
    replicats: int
    graine: int
    me: Intervalle | None = None
    mae: Intervalle | None = None
    rmse: Intervalle | None = None


@dataclass(frozen=True)
class Difference:
    """Différences A - B (MAE, RMSE, |ME|) sur les `valid_time` communs ; négatif = A meilleur."""

    statut: StatutDifference
    n_a: int
    n_b: int
    n_instants: int
    bloc: int | None
    replicats: int
    graine: int
    d_mae: float | None = None
    d_rmse: float | None = None
    d_biais_abs: float | None = None
    ic_mae: Intervalle | None = None
    ic_rmse: Intervalle | None = None
    ic_biais_abs: Intervalle | None = None
    p_a_meilleur: float | None = None  # P(MAE_A < MAE_B) sur les réplicats


def longueur_bloc_politis_white(x: Sequence[float] | Tableau) -> float:
    """Longueur de bloc optimale du bootstrap circulaire (Politis-White 2004, PPW 2009).

    `b = (2 G² / D_CB)^(1/3) n^(1/3)` avec `D_CB = (4/3) g(0)²`, `G = Σ λ(k/M) |k| R(k)`,
    `g(0) = Σ λ(k/M) R(k)` et `λ` le noyau trapézoïdal à sommet plat. `M` vient de la règle
    empirique sur les autocorrélations (`c = 2`, `K_N = max(5, ⌈log10 n⌉)`). Le résultat est
    plafonné à `⌈min(3√n, n/3)⌉`.
    """
    v = np.asarray(x, dtype=np.float64)
    n = v.size
    if n < 2:
        raise ValueError("au moins deux valeurs sont nécessaires")
    eps = v - v.mean()
    k_n = max(5, math.ceil(math.log10(n)))
    m_max = min(math.ceil(math.sqrt(n)) + k_n, n - 1)
    b_max = math.ceil(min(3 * math.sqrt(n), n / 3))
    seuil = 2.0 * math.sqrt(math.log10(n) / n)

    acv = np.empty(m_max + 1)
    acf_abs = np.empty(m_max + 1)
    for k in range(m_max + 1):
        produit = float(eps[k:] @ eps[: n - k])
        acv[k] = produit / n
        denom = math.sqrt(float(eps[k:] @ eps[k:]) * float(eps[: n - k] @ eps[: n - k]))
        acf_abs[k] = abs(produit) / denom if denom > 0 else 0.0
    if acv[0] <= 0:  # série constante : aucune dépendance à préserver
        return 1.0

    m_hat: int | None = None
    for m in range(1, m_max - k_n + 2):
        if bool(np.all(acf_abs[m : m + k_n] < seuil)):
            m_hat = m - 1
            break
    grand_m = min(2 * max(m_hat, 1), m_max) if m_hat is not None else m_max

    retards = np.arange(1, grand_m + 1)
    t = retards / grand_m
    lam = np.where(t <= 0.5, 1.0, 2.0 * (1.0 - t))
    g_0 = acv[0] + 2.0 * float(np.sum(lam * acv[1 : grand_m + 1]))
    grand_g = 2.0 * float(np.sum(lam * retards * acv[1 : grand_m + 1]))
    if g_0 <= 0:
        return 1.0
    d_cb = (4.0 / 3.0) * g_0**2
    b = (2.0 * grand_g**2 / d_cb) ** (1.0 / 3.0) * n ** (1.0 / 3.0)
    return float(min(b, b_max))


def _secondes(instants: Sequence[datetime]) -> NDArray[np.int64]:
    if any(t.tzinfo is None for t in instants):
        raise ValueError("les valid_time doivent être horodatés avec fuseau (UTC)")
    return np.array([round(t.timestamp()) for t in instants], dtype=np.int64)


def _sommes_par_instant(
    secondes: NDArray[np.int64], erreurs: Erreurs
) -> tuple[NDArray[np.int64], Tableau]:
    """Instants triés uniques et matrice `(n_instants, 4)` : `(N, Σe, Σ|e|, Σe²)`."""
    e = np.asarray(erreurs, dtype=np.float64)
    if e.shape != secondes.shape:
        raise ValueError("valid_time et erreurs doivent avoir la même longueur")
    if not np.all(np.isfinite(e)):
        raise ValueError("les erreurs doivent être finies")
    uniques, inverse = np.unique(secondes, return_inverse=True)
    sommes = np.zeros((uniques.size, 4))
    np.add.at(sommes, inverse, np.column_stack([np.ones_like(e), e, np.abs(e), e * e]))
    return uniques, sommes


def _metriques(sommes: Tableau) -> tuple[Tableau, Tableau, Tableau]:
    """`(ME, MAE, RMSE)` depuis des sommes de forme `(..., 4)`."""
    n = sommes[..., 0]
    return sommes[..., 1] / n, sommes[..., 2] / n, np.sqrt(sommes[..., 3] / n)


def choisir_bloc(
    instants: NDArray[np.int64], sommes: Sequence[Tableau], plancher: timedelta = PLANCHER_BLOC
) -> int:
    """Max des longueurs Politis-White des séries par instant (`e`, `|e|`, `e²`), plancher compris.

    Le plancher (24 h par défaut) est converti en instants avec le pas médian entre instants.
    """
    pas = float(np.median(np.diff(instants))) if instants.size > 1 else 3600.0
    b_plancher = math.ceil(plancher.total_seconds() / pas) if pas > 0 else 1
    estimations = [
        longueur_bloc_politis_white(s[:, j] / s[:, 0]) for s in sommes for j in (1, 2, 3)
    ]
    return max(1, b_plancher, math.ceil(max(estimations)))


def poids_bootstrap(
    n: int, bloc: int, replicats: int, rng: np.random.Generator
) -> Iterator[Tableau]:
    """Lots de poids `(lot, n)` : nombre de tirages de chaque instant par réplicat (CBB)."""
    n_blocs = math.ceil(n / bloc)
    decalages = np.arange(bloc)
    lot = max(1, _TAILLE_LOT // max(n, n_blocs * bloc))
    fait = 0
    while fait < replicats:
        b = min(lot, replicats - fait)
        departs = rng.integers(0, n, size=(b, n_blocs))
        idx = ((departs[:, :, None] + decalages) % n).reshape(b, n_blocs * bloc)[:, :n]
        plat = idx + (np.arange(b) * n)[:, None]
        yield np.bincount(plat.ravel(), minlength=b * n).reshape(b, n).astype(np.float64)
        fait += b


def _ic(valeurs: Tableau, niveau: float) -> Intervalle:
    a = (1.0 - niveau) / 2.0
    bas, haut = np.quantile(valeurs, [a, 1.0 - a])
    return Intervalle(float(bas), float(haut))


def _verifier(replicats: int, niveau: float) -> None:
    if replicats < 1:
        raise ValueError("le nombre de réplicats doit être positif")
    if not 0.0 < niveau < 1.0:
        raise ValueError("le niveau doit être dans ]0, 1[")


def intervalles(
    valid_times: Sequence[datetime],
    erreurs: Erreurs,
    *,
    replicats: int = REPLICATS,
    graine: int = GRAINE,
    niveau: float = NIVEAU,
    n_min: int = N_MIN,
    plancher: timedelta = PLANCHER_BLOC,
) -> IntervallesCellule:
    """IC percentile du ME, du MAE et du RMSE d'une cellule par bootstrap circulaire par blocs."""
    _verifier(replicats, niveau)
    instants, sommes = _sommes_par_instant(_secondes(valid_times), erreurs)
    n = len(erreurs)
    vide = IntervallesCellule("insufficient_data", n, instants.size, None, replicats, graine)
    if n < n_min or instants.size < 2:
        return vide
    bloc = choisir_bloc(instants, [sommes], plancher)
    if instants.size < BLOCS_MIN * bloc:
        return IntervallesCellule("insufficient_data", n, instants.size, bloc, replicats, graine)

    rng = np.random.default_rng(graine)
    reps = np.concatenate(
        [w @ sommes for w in poids_bootstrap(instants.size, bloc, replicats, rng)]
    )
    me, mae, rmse = _metriques(reps)
    return IntervallesCellule(
        "ok",
        n,
        instants.size,
        bloc,
        replicats,
        graine,
        me=_ic(me, niveau),
        mae=_ic(mae, niveau),
        rmse=_ic(rmse, niveau),
    )


def difference_appariee(
    valid_times_a: Sequence[datetime],
    erreurs_a: Erreurs,
    valid_times_b: Sequence[datetime],
    erreurs_b: Erreurs,
    *,
    replicats: int = REPLICATS,
    graine: int = GRAINE,
    niveau: float = NIVEAU,
    n_min: int = N_MIN,
    plancher: timedelta = PLANCHER_BLOC,
    plancher_incertitude: float = 0.0,
) -> Difference:
    """Bootstrap apparié de `MAE_A - MAE_B` (et RMSE, |ME|) sur les `valid_time` communs.

    `tied` si l'IC du ΔMAE contient 0 ou si `|ΔMAE| < plancher_incertitude` (station) ;
    sinon `a_meilleur` / `b_meilleur`. Aucune correction de comparaisons multiples ici.
    """
    _verifier(replicats, niveau)
    inst_a, som_a = _sommes_par_instant(_secondes(valid_times_a), erreurs_a)
    inst_b, som_b = _sommes_par_instant(_secondes(valid_times_b), erreurs_b)
    communs, ia, ib = np.intersect1d(inst_a, inst_b, assume_unique=True, return_indices=True)
    som_a, som_b = som_a[ia], som_b[ib]
    n_a, n_b = int(som_a[:, 0].sum()), int(som_b[:, 0].sum())
    if min(n_a, n_b) < n_min or communs.size < 2:
        return Difference("insufficient_data", n_a, n_b, communs.size, None, replicats, graine)
    bloc = choisir_bloc(communs, [som_a, som_b], plancher)
    if communs.size < BLOCS_MIN * bloc:
        return Difference("insufficient_data", n_a, n_b, communs.size, bloc, replicats, graine)

    me_a, mae_a, rmse_a = _metriques(som_a.sum(axis=0))
    me_b, mae_b, rmse_b = _metriques(som_b.sum(axis=0))
    rng = np.random.default_rng(graine)
    lots_a, lots_b = [], []
    for w in poids_bootstrap(communs.size, bloc, replicats, rng):
        lots_a.append(w @ som_a)
        lots_b.append(w @ som_b)
    r_me_a, r_mae_a, r_rmse_a = _metriques(np.concatenate(lots_a))
    r_me_b, r_mae_b, r_rmse_b = _metriques(np.concatenate(lots_b))

    d_mae = float(mae_a - mae_b)
    ic_mae = _ic(r_mae_a - r_mae_b, niveau)
    statut: StatutDifference
    if ic_mae.contient(0.0) or abs(d_mae) < plancher_incertitude:
        statut = "tied"
    else:
        statut = "a_meilleur" if d_mae < 0 else "b_meilleur"
    return Difference(
        statut,
        n_a,
        n_b,
        communs.size,
        bloc,
        replicats,
        graine,
        d_mae=d_mae,
        d_rmse=float(rmse_a - rmse_b),
        d_biais_abs=float(abs(me_a) - abs(me_b)),
        ic_mae=ic_mae,
        ic_rmse=_ic(r_rmse_a - r_rmse_b, niveau),
        ic_biais_abs=_ic(np.abs(r_me_a) - np.abs(r_me_b), niveau),
        p_a_meilleur=float(np.mean(r_mae_a < r_mae_b)),
    )
