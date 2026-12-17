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
  on garde la plus grande, avec un plancher de 24 h.
- **Grille régulière** : les instants sont placés sur une grille de pas médian ; les lacunes
  restent des créneaux vides, si bien qu'un bloc de `L` créneaux couvre toujours `L * pas`
  de temps réel et ne relie jamais deux instants séparés par un trou.
- **IC percentile** à 95 % : respecte les transformations et reste dans le domaine (MAE,
  RMSE ≥ 0). Le BCa n'est pas retenu : son accélération par jackknife n'est pas définie
  simplement pour des données dépendantes (il faudrait un jackknife par blocs).
- **Différence appariée** entre deux sources : mêmes instants tirés pour A et B, sur
  l'intersection exacte de leurs `valid_time`.
- **P(meilleur)** (#198) entre plusieurs sources : mêmes instants (intersection de tous les
  `valid_time`) et mêmes poids pour toutes ; fraction des réplicats où chacune a le plus petit
  MAE, ex æquo partagés à parts égales.
- **ETS de la pluie** (#220) : mêmes règles sur la table de contingence par instant
  `(N, H, FA, M)` ; chaque réplicat recalcule l'ETS (plus grand = meilleur).
- **Données insuffisantes** : moins de `N_MIN` paires, moins de 3 blocs de créneaux observés,
  grille démesurée ou moins de `REPLICATS_MIN` réplicats non vides →
  `insufficient_data`, aucun intervalle n'est produit.
"""

import math
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

import numpy as np
from numpy.typing import NDArray

ALGORITHME = "bootstrap-cbb-1"
NIVEAU = 0.95
# Abaissé de 200 à 50 (décision du 2026-12-17, ~3 semaines de données) : des décisions dès les
# premières semaines, au prix d'IC plus larges. L'IC 95 % et la P(meilleur) restent exigés.
N_MIN = 50
BLOCS_MIN = 3
PLANCHER_BLOC = timedelta(hours=24)
REPLICATS = 1000
REPLICATS_MIN = 200  # en deçà, les quantiles 2,5 % / 97,5 % reposent sur trop peu de tirages
GRAINE = 141
_TAILLE_LOT = 2_000_000  # éléments de la matrice de poids par lot de réplicats
_GRILLE_MAX = 1_000_000  # créneaux (≈ 114 ans au pas horaire)

Tableau = NDArray[np.float64]
Erreurs = Sequence[float] | Tableau
Statut = Literal["ok", "insufficient_data"]
StatutDifference = Literal["insufficient_data", "tied", "a_meilleur", "b_meilleur"]
StatutMeilleur = Literal["ok", "insufficient_data", "source_unique"]
# Écart relatif de MAE en deçà duquel deux sources sont ex æquo sur un réplicat (arrondi des
# sommes flottantes) ; deux sources aux erreurs identiques ont exactement le même MAE.
TOLERANCE_EX_AEQUO = 1e-12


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


_EPOQUE = datetime(1970, 1, 1, tzinfo=UTC)
_MICRO = timedelta(microseconds=1)


def _microsecondes(instants: Sequence[datetime]) -> NDArray[np.int64]:
    """Instants UTC en microsecondes depuis l'époque (précision exacte, sans flottant)."""
    if any(t.tzinfo is None for t in instants):
        raise ValueError("les valid_time doivent être horodatés avec fuseau (UTC)")
    return np.array([(t - _EPOQUE) // _MICRO for t in instants], dtype=np.int64)


def _sommes_par_instant(
    instants: NDArray[np.int64], erreurs: Erreurs
) -> tuple[NDArray[np.int64], Tableau]:
    """Instants triés uniques et matrice `(n_instants, 4)` : `(N, Σe, Σ|e|, Σe²)`."""
    e = np.asarray(erreurs, dtype=np.float64)
    if e.shape != instants.shape:
        raise ValueError("valid_time et erreurs doivent avoir la même longueur")
    if not np.all(np.isfinite(e)):
        raise ValueError("les erreurs doivent être finies")
    uniques, inverse = np.unique(instants, return_inverse=True)
    sommes = np.zeros((uniques.size, 4))
    np.add.at(sommes, inverse, np.column_stack([np.ones_like(e), e, np.abs(e), e * e]))
    return uniques, sommes


def _grille(instants: NDArray[np.int64], *sommes: Tableau) -> tuple[int, list[Tableau]] | None:
    """Range les instants dans les créneaux d'une grille régulière de pas médian.

    Les blocs sont ainsi contigus dans le temps réel : un bloc de `L` créneaux couvre toujours
    `L * pas`, même si la série a des trous (créneaux à `N = 0`, sans poids). Un instant hors
    grille rejoint le créneau `[k * pas, (k + 1) * pas[` qui le contient. `None` si la grille
    dépasse `_GRILLE_MAX` créneaux (lacune démesurée face au pas).
    """
    pas = int(np.median(np.diff(instants)))
    creneaux = (instants - instants[0]) // pas
    taille = int(creneaux[-1]) + 1
    if taille > _GRILLE_MAX:
        return None
    grilles = []
    for s in sommes:
        g = np.zeros((taille, 4))
        np.add.at(g, creneaux, s)
        grilles.append(g)
    return pas, grilles


def _serie_lacunaire(g: Tableau, j: int) -> Tableau:
    """Moyenne par créneau de la colonne `j` ; créneaux vides à la moyenne (vrais retards)."""
    pleins = g[:, 0] > 0
    v = np.zeros(g.shape[0])
    v[pleins] = g[pleins, j] / g[pleins, 0]
    v[~pleins] = v[pleins].mean()
    return v


def _preparer(
    instants: NDArray[np.int64], sommes: Sequence[Tableau], plancher: timedelta
) -> tuple[int | None, list[Tableau] | None]:
    """`(bloc, grilles)` ; `grilles = None` si les données ne permettent pas un IC fiable."""
    prepa = _grille(instants, *sommes)
    if prepa is None:
        return None, None
    pas, grilles = prepa
    bloc = choisir_bloc(pas, grilles, plancher)
    occupes = int(np.count_nonzero(grilles[0][:, 0] > 0))
    if occupes < BLOCS_MIN * bloc:  # créneaux réellement observés, pas la seule étendue
        return bloc, None
    return bloc, grilles


def _metriques(sommes: Tableau) -> tuple[Tableau, Tableau, Tableau]:
    """`(ME, MAE, RMSE)` depuis des sommes de forme `(..., 4)` (NaN si `N = 0`)."""
    with np.errstate(invalid="ignore", divide="ignore"):
        n = sommes[..., 0]
        return sommes[..., 1] / n, sommes[..., 2] / n, np.sqrt(sommes[..., 3] / n)


def choisir_bloc(pas: int, grilles: Sequence[Tableau], plancher: timedelta = PLANCHER_BLOC) -> int:
    """Max des longueurs Politis-White des séries par créneau (`e`, `|e|`, `e²`), plancher compris.

    `pas` en microsecondes ; le plancher (24 h par défaut) est converti en créneaux.
    """
    b_plancher = math.ceil((plancher // _MICRO) / pas)
    estimations = [1.0]
    for g in grilles:
        if g.shape[0] >= 2:
            estimations += [longueur_bloc_politis_white(_serie_lacunaire(g, j)) for j in (1, 2, 3)]
    return max(1, b_plancher, math.ceil(max(estimations)))


def poids_bootstrap(
    n: int, bloc: int, replicats: int, rng: np.random.Generator
) -> Iterator[Tableau]:
    """Lots de poids `(lot, n)` : nombre de tirages de chaque créneau par réplicat (CBB)."""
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
    """IC percentile ; un réplicat sans aucune paire (NaN) est ignoré."""
    a = (1.0 - niveau) / 2.0
    bas, haut = np.nanquantile(valeurs, [a, 1.0 - a])
    return Intervalle(float(bas), float(haut))


def _verifier(replicats: int, niveau: float) -> None:
    if replicats < REPLICATS_MIN:
        raise ValueError(f"au moins {REPLICATS_MIN} réplicats sont nécessaires")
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
    return intervalles_microsecondes(
        _microsecondes(valid_times),
        erreurs,
        replicats=replicats,
        graine=graine,
        niveau=niveau,
        n_min=n_min,
        plancher=plancher,
    )


def intervalles_microsecondes(
    instants_us: NDArray[np.int64],
    erreurs: Erreurs,
    *,
    replicats: int = REPLICATS,
    graine: int = GRAINE,
    niveau: float = NIVEAU,
    n_min: int = N_MIN,
    plancher: timedelta = PLANCHER_BLOC,
) -> IntervallesCellule:
    """Comme `intervalles`, avec les `valid_time` en microsecondes UTC depuis l'époque."""
    _verifier(replicats, niveau)
    instants, sommes = _sommes_par_instant(np.asarray(instants_us, dtype=np.int64), erreurs)
    n = len(erreurs)
    if n < n_min or instants.size < 2:
        return IntervallesCellule("insufficient_data", n, instants.size, None, replicats, graine)
    bloc, grilles = _preparer(instants, [sommes], plancher)
    if grilles is None or bloc is None:
        return IntervallesCellule("insufficient_data", n, instants.size, bloc, replicats, graine)
    (grille,) = grilles

    rng = np.random.default_rng(graine)
    reps = np.concatenate(
        [w @ grille for w in poids_bootstrap(grille.shape[0], bloc, replicats, rng)]
    )
    me, mae, rmse = _metriques(reps)
    if np.count_nonzero(np.isfinite(mae)) < REPLICATS_MIN:
        return IntervallesCellule("insufficient_data", n, instants.size, bloc, replicats, graine)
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
    inst_a, som_a = _sommes_par_instant(_microsecondes(valid_times_a), erreurs_a)
    inst_b, som_b = _sommes_par_instant(_microsecondes(valid_times_b), erreurs_b)
    communs, ia, ib = np.intersect1d(inst_a, inst_b, assume_unique=True, return_indices=True)
    som_a, som_b = som_a[ia], som_b[ib]
    n_a, n_b = int(som_a[:, 0].sum()), int(som_b[:, 0].sum())
    if min(n_a, n_b) < n_min or communs.size < 2:
        return Difference("insufficient_data", n_a, n_b, communs.size, None, replicats, graine)
    bloc, grilles = _preparer(communs, [som_a, som_b], plancher)
    if grilles is None or bloc is None:
        return Difference("insufficient_data", n_a, n_b, communs.size, bloc, replicats, graine)
    grille_a, grille_b = grilles

    me_a, mae_a, rmse_a = _metriques(som_a.sum(axis=0))
    me_b, mae_b, rmse_b = _metriques(som_b.sum(axis=0))
    rng = np.random.default_rng(graine)
    lots_a, lots_b = [], []
    for w in poids_bootstrap(grille_a.shape[0], bloc, replicats, rng):
        lots_a.append(w @ grille_a)
        lots_b.append(w @ grille_b)
    r_me_a, r_mae_a, r_rmse_a = _metriques(np.concatenate(lots_a))
    r_me_b, r_mae_b, r_rmse_b = _metriques(np.concatenate(lots_b))
    valides = np.isfinite(r_mae_a)  # A et B partagent les mêmes créneaux, donc les mêmes NaN
    if np.count_nonzero(valides) < REPLICATS_MIN:
        return Difference("insufficient_data", n_a, n_b, communs.size, bloc, replicats, graine)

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
        p_a_meilleur=float(np.mean(r_mae_a[valides] < r_mae_b[valides])),
    )


@dataclass(frozen=True)
class IntervallesBrier:
    """IC du Brier et du BSS (contre la climatologie de l'échantillon) d'une cellule (#233).

    `bss` absent quand l'IC du Brier l'est, ou quand un réplicat valide n'a aucune variance
    climatologique (`ō` du réplicat à 0 ou 1, pluie absente du réplicat) : écarter ces réplicats
    biaiserait l'IC, le BSS reste alors indicatif.
    """

    statut: Statut
    n: int
    n_instants: int
    bloc: int | None
    replicats: int
    graine: int
    brier: Intervalle | None = None
    bss: Intervalle | None = None


@dataclass(frozen=True)
class DifferenceBrier:
    """`BS_A - BS_B` sur les `valid_time` communs (#233) ; négatif = A meilleur."""

    statut: StatutDifference
    n_a: int
    n_b: int
    n_instants: int
    bloc: int | None
    replicats: int
    graine: int
    d_brier: float | None = None
    ic: Intervalle | None = None
    p_a_meilleur: float | None = None  # P(BS_A < BS_B) sur les réplicats, ex æquo partagés


def _sommes_brier(
    instants: NDArray[np.int64], probabilites: Sequence[float], evenements: Sequence[bool]
) -> tuple[NDArray[np.int64], Tableau, Tableau]:
    """Sommes par instant de `e = p - o` (comme `_sommes_par_instant`) et de `o` (colonne 1)."""
    p = np.asarray(probabilites, dtype=np.float64)
    o = np.asarray(evenements, dtype=np.float64)
    if p.shape != o.shape:
        raise ValueError("probabilités et événements doivent avoir la même longueur")
    uniques, sommes_e = _sommes_par_instant(instants, p - o)
    _, sommes_o = _sommes_par_instant(instants, o)
    return uniques, sommes_e, sommes_o


def _brier_bss(sommes_e: Tableau, sommes_o: Tableau) -> tuple[Tableau, Tableau]:
    """`(BS, BSS)` depuis des sommes `(..., 4)` ; NaN si `N = 0` ou si `ō ∈ {0, 1}` (BSS)."""
    with np.errstate(invalid="ignore", divide="ignore"):
        n = sommes_e[..., 0]
        score = sommes_e[..., 3] / n
        o_barre = sommes_o[..., 1] / n
        reference = o_barre * (1.0 - o_barre)
        bss = np.where(reference > 0.0, 1.0 - score / reference, np.nan)
    return score, bss


def intervalles_brier(
    valid_times: Sequence[datetime],
    probabilites: Sequence[float],
    evenements: Sequence[bool],
    *,
    replicats: int = REPLICATS,
    graine: int = GRAINE,
    niveau: float = NIVEAU,
    n_min: int = N_MIN,
    plancher: timedelta = PLANCHER_BLOC,
) -> IntervallesBrier:
    """IC percentile du Brier et du BSS par bootstrap circulaire par blocs.

    Bloc et poids identiques à `intervalles` sur `e = p - o` (même grille, même graine) ; chaque
    réplicat recalcule sa climatologie `ō (1 - ō)` : le BSS de l'échantillon est rééchantillonné
    en entier, numérateur et référence ensemble. Le bloc est choisi sur `e` seul (pas sur `o`),
    par choix : l'IC du Brier reste celui de `intervalles`, et le BSS en partage les poids.
    """
    _verifier(replicats, niveau)
    instants, sommes_e, sommes_o = _sommes_brier(
        _microsecondes(valid_times), probabilites, evenements
    )
    n = len(probabilites)

    def insuffisant(bloc: int | None = None) -> IntervallesBrier:
        return IntervallesBrier("insufficient_data", n, instants.size, bloc, replicats, graine)

    if n < n_min or instants.size < 2:
        return insuffisant()
    bloc, grilles = _preparer(instants, [sommes_e], plancher)
    if grilles is None or bloc is None:
        return insuffisant(bloc)
    (grille_e,) = grilles
    prepa = _grille(instants, sommes_o)  # mêmes instants : même pas, même taille
    if prepa is None:
        return insuffisant(bloc)
    (grille_o,) = prepa[1]

    rng = np.random.default_rng(graine)
    lots_e, lots_o = [], []
    for w in poids_bootstrap(grille_e.shape[0], bloc, replicats, rng):
        lots_e.append(w @ grille_e)
        lots_o.append(w @ grille_o)
    score, bss = _brier_bss(np.concatenate(lots_e), np.concatenate(lots_o))
    valides = np.isfinite(score)
    if np.count_nonzero(valides) < REPLICATS_MIN:
        return insuffisant(bloc)
    ic_bss = _ic(bss[valides], niveau) if np.all(np.isfinite(bss[valides])) else None
    return IntervallesBrier(
        "ok", n, instants.size, bloc, replicats, graine, brier=_ic(score, niveau), bss=ic_bss
    )


def difference_brier(
    valid_times_a: Sequence[datetime],
    probabilites_a: Sequence[float],
    evenements_a: Sequence[bool],
    valid_times_b: Sequence[datetime],
    probabilites_b: Sequence[float],
    evenements_b: Sequence[bool],
    *,
    replicats: int = REPLICATS,
    graine: int = GRAINE,
    niveau: float = NIVEAU,
    n_min: int = N_MIN,
    plancher: timedelta = PLANCHER_BLOC,
) -> DifferenceBrier:
    """Bootstrap apparié de `BS_A - BS_B` sur les `valid_time` communs (#233).

    Mêmes règles que `difference_appariee` : bloc commun, mêmes poids pour A et B ; `tied` si
    l'IC du ΔBS contient 0, sinon `a_meilleur` / `b_meilleur`. Aucune correction de
    comparaisons multiples ici.
    """
    _verifier(replicats, niveau)
    inst_a, som_a, _ = _sommes_brier(_microsecondes(valid_times_a), probabilites_a, evenements_a)
    inst_b, som_b, _ = _sommes_brier(_microsecondes(valid_times_b), probabilites_b, evenements_b)
    communs, ia, ib = np.intersect1d(inst_a, inst_b, assume_unique=True, return_indices=True)
    som_a, som_b = som_a[ia], som_b[ib]
    n_a, n_b = int(som_a[:, 0].sum()), int(som_b[:, 0].sum())

    def insuffisant(bloc: int | None = None) -> DifferenceBrier:
        return DifferenceBrier("insufficient_data", n_a, n_b, communs.size, bloc, replicats, graine)

    if min(n_a, n_b) < n_min or communs.size < 2:
        return insuffisant()
    bloc, grilles = _preparer(communs, [som_a, som_b], plancher)
    if grilles is None or bloc is None:
        return insuffisant(bloc)
    grille_a, grille_b = grilles

    rng = np.random.default_rng(graine)
    lots_a, lots_b = [], []
    for w in poids_bootstrap(grille_a.shape[0], bloc, replicats, rng):
        lots_a.append(w @ grille_a)
        lots_b.append(w @ grille_b)
    reps_a, reps_b = np.concatenate(lots_a), np.concatenate(lots_b)
    with np.errstate(invalid="ignore", divide="ignore"):
        r_a = reps_a[:, 3] / reps_a[:, 0]
        r_b = reps_b[:, 3] / reps_b[:, 0]
    valides = np.isfinite(r_a) & np.isfinite(r_b)
    if np.count_nonzero(valides) < REPLICATS_MIN:
        return insuffisant(bloc)

    d = float(som_a[:, 3].sum() / n_a - som_b[:, 3].sum() / n_b)
    ic = _ic((r_a - r_b)[valides], niveau)
    statut: StatutDifference = (
        "tied" if ic.contient(0.0) else "a_meilleur" if d < 0 else "b_meilleur"
    )
    # Ex æquo sur un réplicat : point partagé à parts égales, comme `probabilites_meilleur`.
    ra, rb = r_a[valides], r_b[valides]
    egaux = np.isclose(ra, rb, rtol=TOLERANCE_EX_AEQUO, atol=0.0)
    p_a = float(np.mean((ra < rb) & ~egaux) + 0.5 * np.mean(egaux))
    return DifferenceBrier(
        statut,
        n_a,
        n_b,
        communs.size,
        bloc,
        replicats,
        graine,
        d_brier=d,
        ic=ic,
        p_a_meilleur=p_a,
    )


@dataclass(frozen=True)
class ProbabilitesMeilleur[K]:
    """P(meilleur) des sources d'une cellule ; `p` et `replicats_valides` seulement si `ok`.

    `n` et `mae` : paires et MAE de chaque source sur les instants communs (renseignés quel que
    soit le statut, `mae` absent pour une source sans paire commune).
    """

    statut: StatutMeilleur
    n: dict[K, int]
    n_instants: int
    bloc: int | None
    replicats: int
    graine: int
    mae: dict[K, float]
    p: dict[K, float] | None = None
    replicats_valides: int = 0


def probabilites_meilleur[K](
    series: Mapping[K, tuple[NDArray[np.int64], Erreurs]],
    *,
    replicats: int = REPLICATS,
    graine: int = GRAINE,
    n_min: int = N_MIN,
    plancher: timedelta = PLANCHER_BLOC,
) -> ProbabilitesMeilleur[K]:
    """P(meilleur) : fraction des réplicats où chaque source obtient le plus petit MAE.

    `series` : par source, `valid_time` en microsecondes UTC depuis l'époque et erreurs. Toutes
    les sources sont restreintes aux mêmes instants (intersection exacte des `valid_time`) et
    chaque réplicat applique les **mêmes** poids de créneaux à toutes (bootstrap circulaire
    par blocs, bloc commun : le plus long des Politis-White de toutes les sources). Ex æquo
    sur un réplicat (MAE égaux à `TOLERANCE_EX_AEQUO` relative près) : le point est partagé à
    parts égales ; la somme des P(meilleur) d'une cellule vaut donc 1. Les réplicats sans
    aucune paire (NaN) sont écartés du dénominateur.

    `source_unique` sous deux sources (aucune comparaison) ; `insufficient_data` si une source
    a moins de `n_min` paires communes ou si le bootstrap n'est pas fiable (voir `intervalles`).
    """
    _verifier(replicats, NIVEAU)
    if not series:
        raise ValueError("au moins une source est nécessaire")
    cles = list(series)
    par_source = [
        _sommes_par_instant(np.asarray(series[k][0], dtype=np.int64), series[k][1]) for k in cles
    ]
    communs = par_source[0][0]
    for instants, _ in par_source[1:]:
        communs = np.intersect1d(communs, instants, assume_unique=True)
    # `communs` est inclus dans les instants triés uniques de chaque source.
    alignees = [s[np.searchsorted(i, communs)] for i, s in par_source]
    n = {k: int(a[:, 0].sum()) for k, a in zip(cles, alignees, strict=True)}
    mae = {
        k: float(a[:, 2].sum() / a[:, 0].sum())
        for k, a in zip(cles, alignees, strict=True)
        if a[:, 0].sum() > 0
    }

    def sans_p(statut: StatutMeilleur, bloc: int | None = None) -> ProbabilitesMeilleur[K]:
        return ProbabilitesMeilleur(statut, n, communs.size, bloc, replicats, graine, mae)

    if len(cles) < 2:
        return sans_p("source_unique")
    if min(n.values()) < n_min or communs.size < 2:
        return sans_p("insufficient_data")
    bloc, grilles = _preparer(communs, alignees, plancher)
    if grilles is None or bloc is None:
        return sans_p("insufficient_data", bloc)

    rng = np.random.default_rng(graine)
    parts = np.zeros(len(cles))
    valides = 0
    for w in poids_bootstrap(grilles[0].shape[0], bloc, replicats, rng):
        # (lot, sources) : MAE de chaque source sous les mêmes poids.
        maes = np.column_stack([_metriques(w @ g)[1] for g in grilles])
        maes = maes[np.all(np.isfinite(maes), axis=1)]  # mêmes créneaux, donc mêmes NaN
        mini = maes.min(axis=1, keepdims=True)
        gagnants = np.isclose(maes, mini, rtol=TOLERANCE_EX_AEQUO, atol=0.0)
        parts += (gagnants / gagnants.sum(axis=1, keepdims=True)).sum(axis=0)
        valides += maes.shape[0]
    if valides < REPLICATS_MIN:
        return sans_p("insufficient_data", bloc)
    return ProbabilitesMeilleur(
        "ok",
        n,
        communs.size,
        bloc,
        replicats,
        graine,
        mae,
        p={k: float(v / valides) for k, v in zip(cles, parts, strict=True)},
        replicats_valides=valides,
    )


# --- ETS de la pluie (#220) ---------------------------------------------------------------


@dataclass(frozen=True)
class DifferenceETS:
    """`ETS_A - ETS_B` sur les `valid_time` communs (#220) ; **positif** = A meilleur.

    `p_valeur` : p bootstrap bilatérale de `ΔETS = 0`, `2 (k + 1) / (B + 1)` avec `k` le plus
    petit des nombres de réplicats `Δ* <= 0` et `Δ* >= 0`, cohérente avec l'IC percentile (IC à
    95 % sans 0 ⇔ p < 5 %, aux arrondis près). Elle sert à la correction de Benjamini-Hochberg.

    Les réplicats où un ETS n'est pas défini (ni pluie prévue ni observée tirée) sont écartés ;
    `replicats_valides` en donne le nombre. Ce filtre n'est pas neutre si la pluie est très
    rare : il est alors plus fréquent et l'IC moins fiable.
    """

    statut: StatutDifference
    n_a: int
    n_b: int
    n_instants: int
    bloc: int | None
    replicats: int
    graine: int
    d_ets: float | None = None
    ic: Intervalle | None = None
    p_a_meilleur: float | None = None  # P(ETS_A > ETS_B) sur les réplicats, ex æquo partagés
    p_valeur: float | None = None
    replicats_valides: int = 0


def _sommes_contingence(
    instants: NDArray[np.int64], prevu: Sequence[bool], observe: Sequence[bool]
) -> tuple[NDArray[np.int64], Tableau]:
    """Instants triés uniques et matrice `(n_instants, 4)` : `(N, H, FA, M)` par instant."""
    f = np.asarray(prevu, dtype=bool)
    o = np.asarray(observe, dtype=bool)
    if f.shape != instants.shape or o.shape != instants.shape:
        raise ValueError("valid_time, prévisions et observations doivent avoir la même longueur")
    uniques, inverse = np.unique(instants, return_inverse=True)
    sommes = np.zeros((uniques.size, 4))
    colonnes = np.column_stack([np.ones(f.size), f & o, f & ~o, ~f & o]).astype(np.float64)
    np.add.at(sommes, inverse, colonnes)
    return uniques, sommes


def ets(sommes: Tableau) -> Tableau:
    """ETS depuis des sommes `(..., 4)` `(N, H, FA, M)` ; NaN si non défini.

    `ETS = (H - He) / (H + FA + M - He)`, `He = (H + M)(H + FA) / N` : coups au but attendus par
    hasard. Non défini si `N = 0` ou si le dénominateur est nul (ni pluie prévue ni observée).
    """
    with np.errstate(invalid="ignore", divide="ignore"):
        n, h, fa, m = (sommes[..., j] for j in range(4))
        hasard = (h + m) * (h + fa) / n
        den = h + fa + m - hasard
        return np.where(den > 0, (h - hasard) / den, np.nan)


def _series_ets(
    valid_times: Sequence[datetime], prevu: Sequence[bool], observe: Sequence[bool]
) -> tuple[NDArray[np.int64], Tableau]:
    return _sommes_contingence(_microsecondes(valid_times), prevu, observe)


def difference_ets(
    valid_times_a: Sequence[datetime],
    prevu_a: Sequence[bool],
    observe_a: Sequence[bool],
    valid_times_b: Sequence[datetime],
    prevu_b: Sequence[bool],
    observe_b: Sequence[bool],
    *,
    replicats: int = REPLICATS,
    graine: int = GRAINE,
    niveau: float = NIVEAU,
    n_min: int = N_MIN,
    plancher: timedelta = PLANCHER_BLOC,
) -> DifferenceETS:
    """Bootstrap apparié de `ETS_A - ETS_B` sur les `valid_time` communs (#220).

    Mêmes règles que `difference_brier` : bloc commun, mêmes poids pour A et B, réplicats où un
    ETS n'est pas défini écartés ; `tied` si l'IC du ΔETS contient 0, sinon `a_meilleur` (ΔETS
    > 0) ou `b_meilleur`. Aucune correction de comparaisons multiples ici (`p_valeur` brute).
    """
    _verifier(replicats, niveau)
    inst_a, som_a = _series_ets(valid_times_a, prevu_a, observe_a)
    inst_b, som_b = _series_ets(valid_times_b, prevu_b, observe_b)
    communs, ia, ib = np.intersect1d(inst_a, inst_b, assume_unique=True, return_indices=True)
    som_a, som_b = som_a[ia], som_b[ib]
    n_a, n_b = int(som_a[:, 0].sum()), int(som_b[:, 0].sum())

    def insuffisant(bloc: int | None = None) -> DifferenceETS:
        return DifferenceETS("insufficient_data", n_a, n_b, communs.size, bloc, replicats, graine)

    if min(n_a, n_b) < n_min or communs.size < 2:
        return insuffisant()
    point_a, point_b = float(ets(som_a.sum(axis=0))), float(ets(som_b.sum(axis=0)))
    if not (math.isfinite(point_a) and math.isfinite(point_b)):
        return insuffisant()
    bloc, grilles = _preparer(communs, [som_a, som_b], plancher)
    if grilles is None or bloc is None:
        return insuffisant(bloc)
    grille_a, grille_b = grilles

    rng = np.random.default_rng(graine)
    lots_a, lots_b = [], []
    for w in poids_bootstrap(grille_a.shape[0], bloc, replicats, rng):
        lots_a.append(ets(w @ grille_a))
        lots_b.append(ets(w @ grille_b))
    r_a, r_b = np.concatenate(lots_a), np.concatenate(lots_b)
    valides = np.isfinite(r_a) & np.isfinite(r_b)
    if np.count_nonzero(valides) < REPLICATS_MIN:
        return insuffisant(bloc)

    d = point_a - point_b
    delta = (r_a - r_b)[valides]
    ic = _ic(delta, niveau)
    statut: StatutDifference = (
        "tied" if ic.contient(0.0) else "a_meilleur" if d > 0 else "b_meilleur"
    )
    # (k + 1) / (B + 1) : jamais 0 sur un nombre fini de réplicats (Davison et Hinkley 1997).
    k = int(min(np.count_nonzero(delta <= 0.0), np.count_nonzero(delta >= 0.0)))
    p_valeur = min(1.0, 2.0 * (k + 1) / (delta.size + 1))
    ra, rb = r_a[valides], r_b[valides]
    egaux = np.isclose(ra, rb, rtol=TOLERANCE_EX_AEQUO, atol=0.0)
    p_a = float(np.mean((ra > rb) & ~egaux) + 0.5 * np.mean(egaux))
    return DifferenceETS(
        statut,
        n_a,
        n_b,
        communs.size,
        bloc,
        replicats,
        graine,
        d_ets=d,
        ic=ic,
        p_a_meilleur=p_a,
        p_valeur=p_valeur,
        replicats_valides=int(delta.size),
    )


@dataclass(frozen=True)
class MeilleurETS[K]:
    """P(meilleur) sur l'ETS ; `p` seulement si `ok`. `n` et `ets` sur les instants communs."""

    statut: StatutMeilleur
    n: dict[K, int]
    n_instants: int
    bloc: int | None
    replicats: int
    graine: int
    ets: dict[K, float]  # ETS ponctuel ; absent si non défini
    p: dict[K, float] | None = None
    replicats_valides: int = 0


def probabilites_meilleur_ets[K](
    series: Mapping[K, tuple[Sequence[datetime], Sequence[bool], Sequence[bool]]],
    *,
    replicats: int = REPLICATS,
    graine: int = GRAINE,
    n_min: int = N_MIN,
    plancher: timedelta = PLANCHER_BLOC,
) -> MeilleurETS[K]:
    """P(meilleur) : fraction des réplicats où chaque source a le **plus grand** ETS (#220).

    `series` : par source, `(valid_time, prévu, observé)`. Comme `probabilites_meilleur` :
    intersection exacte des instants, mêmes poids pour toutes les sources, ex æquo partagés
    (somme 1). Un réplicat où l'ETS d'une source n'est pas défini est écarté.
    """
    _verifier(replicats, NIVEAU)
    if not series:
        raise ValueError("au moins une source est nécessaire")
    cles = list(series)
    par_source = [_series_ets(*series[k]) for k in cles]
    communs = par_source[0][0]
    for instants, _ in par_source[1:]:
        communs = np.intersect1d(communs, instants, assume_unique=True)
    alignees = [s[np.searchsorted(i, communs)] for i, s in par_source]
    n = {k: int(a[:, 0].sum()) for k, a in zip(cles, alignees, strict=True)}
    points = {k: float(ets(a.sum(axis=0))) for k, a in zip(cles, alignees, strict=True)}
    ponctuels = {k: v for k, v in points.items() if math.isfinite(v)}

    def sans_p(statut: StatutMeilleur, bloc: int | None = None) -> MeilleurETS[K]:
        return MeilleurETS(statut, n, communs.size, bloc, replicats, graine, ponctuels)

    if len(cles) < 2:
        return sans_p("source_unique")
    if min(n.values()) < n_min or communs.size < 2 or len(ponctuels) < len(cles):
        return sans_p("insufficient_data")
    bloc, grilles = _preparer(communs, alignees, plancher)
    if grilles is None or bloc is None:
        return sans_p("insufficient_data", bloc)

    rng = np.random.default_rng(graine)
    parts = np.zeros(len(cles))
    valides = 0
    for w in poids_bootstrap(grilles[0].shape[0], bloc, replicats, rng):
        scores = np.column_stack([ets(w @ g) for g in grilles])
        scores = scores[np.all(np.isfinite(scores), axis=1)]
        if scores.shape[0] == 0:
            continue
        maxi = scores.max(axis=1, keepdims=True)
        gagnants = np.isclose(scores, maxi, rtol=TOLERANCE_EX_AEQUO, atol=0.0)
        parts += (gagnants / gagnants.sum(axis=1, keepdims=True)).sum(axis=0)
        valides += scores.shape[0]
    if valides < REPLICATS_MIN:
        return sans_p("insufficient_data", bloc)
    return MeilleurETS(
        "ok",
        n,
        communs.size,
        bloc,
        replicats,
        graine,
        ponctuels,
        p={k: float(v / valides) for k, v in zip(cles, parts, strict=True)},
        replicats_valides=valides,
    )
