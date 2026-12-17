"""Sélection de source pour la pluie par ETS apparié (#220).

Le MAE seul récompense la prévision « 0 mm » (la pluie est intermittente), et le Brier d'une
prévision déterministe (0 ou 100 %) se réduit au taux d'erreur, qui la récompense aussi. Le
critère retenu est l'**ETS** (equitable threat score) au seuil `SEUIL_DECISION` (« il pleut ») :
il corrige les coups au but dus au hasard, donc une source qui ne prévoit jamais de pluie vaut 0.
Le Brier reste réservé aux sources probabilistes (#218).

Par cellule `(station, tranche d'échéance)`, sur l'intersection des `valid_time` de toutes ses
sources (`precipitations.intersection`) :
1. ETS de chaque source et **P(meilleur)** (`bootstrap.probabilites_meilleur_ets`) : bootstrap
   circulaire par blocs, mêmes instants et mêmes poids pour toutes, ex æquo partagés ;
2. le **premier** (plus grand ETS) est comparé à chaque autre source par **différence appariée**
   (`bootstrap.difference_ets`) : IC 95 % du ΔETS et p-valeur bootstrap ;
3. **Benjamini-Hochberg** sur toutes les comparaisons de toutes les cellules du lancement ;
4. `selected` si, contre chaque autre source, l'IC du ΔETS exclut 0 en faveur du premier et la
   p ajustée BH est < 5 % ; sinon `tied` (sources indiscernables listées) ; `insufficient_data`
   sous `N_MIN` paires, sans P(meilleur) ou sans test possible. Règle des jumelles comme
   `selection` (#210) : des sources du même modèle numérique indiscernables du premier ne
   l'empêchent pas d'être retenu si tous les autres modèles sont départagés.

Limite : le premier est désigné sur les mêmes données que les tests (léger optimisme du
gagnant), compensé en partie par l'exigence d'une différence significative contre **chaque**
autre source. Plusieurs runs d'une source au même instant comptent chacun, comme pour le MAE.

Pas de plancher d'incertitude : il porte sur des écarts en unités physiques, pas sur un score
catégoriel. Les autres seuils (`precipitations.SEUILS_MM`) restent descriptifs (`wsb precip`).
Calcul déterministe (graine fixe), sans LLM, tout en UTC. Journalisé chaque semaine (#257) par
`selection_hebdo`, stations regroupées (`regrouper_stations`), score `ets` au seuil
`SEUIL_DECISION`, sans hystérésis.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from wsb.pipeline import bootstrap as bs
from wsb.pipeline import diebold_mariano as dm
from wsb.pipeline import precipitations as pr
from wsb.pipeline.rapport import BANDEAU
from wsb.schema import LEAD_BINS

# -1 : N_MIN 200, sources arrêtées comprises ; -2 : N_MIN 50, sources arrêtées exclues.
ALGORITHME = "selection-pluie-ets-2"
SEUIL_DECISION = 0.2  # mm/h, inclusif : « il pleut »
N_MIN = bs.N_MIN
ALPHA = dm.SEUIL

Statut = Literal["selected", "tied", "insufficient_data"]


@dataclass(frozen=True)
class CandidatPluie:
    source: str
    n: int
    ets: float | None
    p_meilleur: float | None
    modele: str | None = None


@dataclass(frozen=True)
class ComparaisonPluie:
    """Premier contre `autre` : `difference.d_ets = ETS_premier - ETS_autre`."""

    autre: str
    difference: bs.DifferenceETS
    p_bh: float | None


@dataclass(frozen=True)
class DecisionPluie:
    station: str
    lead_bin: str
    seuil: float
    statut: Statut
    retenue: str | None
    premier: str | None
    candidats: tuple[CandidatPluie, ...]  # par ETS décroissant
    comparaisons: tuple[ComparaisonPluie, ...]
    motif: str


@dataclass(frozen=True)
class _Cellule:
    station: str
    lead_bin: str
    candidats: tuple[CandidatPluie, ...]
    meilleur: bs.MeilleurETS[str]
    series: dict[str, tuple[list[datetime], list[bool], list[bool]]]


def _nombre(x: float) -> str:
    return f"{x:.3g}"


def _cellules(
    lignes: Sequence[pr.Ligne],
    modeles: Mapping[str, str | None],
    seuil: float,
    *,
    replicats: int,
    graine: int,
    n_min: int,
) -> list[_Cellule]:
    groupes: dict[tuple[str, str], dict[str, tuple[list[datetime], list[bool], list[bool]]]] = {}
    for li in pr.intersection(lignes):
        t, f, o = groupes.setdefault((li.station, li.lead_bin), {}).setdefault(
            li.source, ([], [], [])
        )
        t.append(li.valid_time)
        f.append(li.prevision >= seuil)
        o.append(li.observation >= seuil)
    rang = {b: i for i, b in enumerate(LEAD_BINS)}
    cellules = []
    for sta, lbin in sorted(groupes, key=lambda k: (k[0], rang.get(k[1], len(rang)), k[1])):
        series = groupes[(sta, lbin)]
        meilleur = bs.probabilites_meilleur_ets(
            series, replicats=replicats, graine=graine, n_min=n_min
        )
        p = meilleur.p or {}
        candidats = tuple(
            sorted(
                (
                    CandidatPluie(
                        src, meilleur.n[src], meilleur.ets.get(src), p.get(src), modeles.get(src)
                    )
                    for src in series
                ),
                key=lambda c: (c.ets is None, -(c.ets or 0.0), c.source),
            )
        )
        cellules.append(_Cellule(sta, lbin, candidats, meilleur, series))
    return cellules


def _decider(
    c: _Cellule, comparaisons: Sequence[ComparaisonPluie], seuil: float, n_min: int
) -> DecisionPluie:
    premier = c.candidats[0]

    def decision(statut: Statut, retenue: str | None, motif: str) -> DecisionPluie:
        return DecisionPluie(
            c.station,
            c.lead_bin,
            seuil,
            statut,
            retenue,
            premier.source,
            c.candidats,
            tuple(comparaisons),
            motif,
        )

    if len(c.candidats) < 2:
        return decision("insufficient_data", None, "moins de deux sources dans la cellule")
    trop_peu = sorted(x.source for x in c.candidats if x.n < n_min)
    if trop_peu:
        return decision(
            "insufficient_data", None, f"moins de {n_min} paires : {', '.join(trop_peu)}"
        )
    sans_ets = sorted(x.source for x in c.candidats if x.ets is None)
    if sans_ets:
        return decision(
            "insufficient_data",
            None,
            f"ETS non défini (ni pluie prévue ni observée) : {', '.join(sans_ets)}",
        )
    if c.meilleur.statut != "ok":
        return decision("insufficient_data", None, "P(meilleur) indisponible (bootstrap)")
    sans_test = sorted(
        x.autre
        for x in comparaisons
        if x.difference.statut == "insufficient_data" or x.p_bh is None
    )
    if sans_test:
        return decision(
            "insufficient_data", None, f"différence appariée indisponible : {', '.join(sans_test)}"
        )

    assert premier.ets is not None
    indiscernables: list[str] = []
    raisons: list[str] = []
    for x in comparaisons:
        d = x.difference
        assert d.ic is not None and x.p_bh is not None
        if d.statut != "a_meilleur" or x.p_bh >= ALPHA:
            indiscernables.append(x.autre)
            raisons.append(
                f"{x.autre} : ΔETS {_nombre(d.d_ets or 0.0)}, "
                f"IC95 % [{_nombre(d.ic.bas)} ; {_nombre(d.ic.haut)}], p BH {_nombre(x.p_bh)}"
            )
    suivants = c.candidats[1:]
    if not indiscernables:
        second = suivants[0]
        assert second.ets is not None
        return decision(
            "selected",
            premier.source,
            f"{premier.source} retenue : ETS significativement plus grand que chaque autre "
            f"source (IC du ΔETS sans 0, p BH < {ALPHA:g}), écart au second ({second.source}) "
            f"{_nombre(premier.ets - second.ets)}",
        )
    modele = premier.modele
    jumelles = [x for x in suivants if x.source in indiscernables]
    autres = [x for x in suivants if x.modele is None or x.modele != modele]
    if modele is not None and autres and all(x.modele == modele for x in jumelles):
        return decision(
            "selected",
            premier.source,
            f"{premier.source} retenue : modèle {modele} significativement meilleur que chaque "
            "autre modèle ; jumelle(s) du même modèle, indiscernable(s) : " + " | ".join(raisons),
        )
    return decision(
        "tied",
        None,
        f"{len(indiscernables) + 1} sources indiscernables de {premier.source} — "
        + " | ".join(raisons),
    )


def selectionner(
    lignes: Sequence[pr.Ligne],
    modeles: Mapping[str, str | None] | None = None,
    *,
    seuil: float = SEUIL_DECISION,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
    n_min: int = N_MIN,
) -> list[DecisionPluie]:
    """Décision par `(station, lead_bin)` ; BH sur toutes les comparaisons du lancement."""
    if not seuil > 0:
        raise ValueError("le seuil de pluie doit être strictement positif")
    cellules = _cellules(
        lignes, modeles or {}, seuil, replicats=replicats, graine=graine, n_min=n_min
    )
    brutes: list[list[tuple[str, bs.DifferenceETS]]] = []
    for c in cellules:
        premier = c.candidats[0].source
        ta, fa, oa = c.series[premier]
        brutes.append(
            [
                (
                    x.source,
                    bs.difference_ets(
                        ta,
                        fa,
                        oa,
                        *c.series[x.source],
                        replicats=replicats,
                        graine=graine,
                        n_min=n_min,
                    ),
                )
                for x in c.candidats[1:]
            ]
        )
    testables = [
        (i, j, d.p_valeur)
        for i, liste in enumerate(brutes)
        for j, (_, d) in enumerate(liste)
        if d.p_valeur is not None
    ]
    ajustees = dm.benjamini_hochberg([p for _, _, p in testables])
    p_bh = {(i, j): q for (i, j, _), q in zip(testables, ajustees, strict=True)}
    return [
        _decider(
            c,
            [
                ComparaisonPluie(autre, d, p_bh.get((i, j)))
                for j, (autre, d) in enumerate(brutes[i])
            ],
            seuil,
            n_min,
        )
        for i, c in enumerate(cellules)
    ]


TOUTES = "toutes"  # stations regroupées, comme les décisions au MAE du journal (#257)


def regrouper_stations(lignes: Sequence[pr.Ligne]) -> list[pr.Ligne]:
    """Lignes de toutes les stations sous une seule cellule par tranche, pour le journal.

    Par tranche, seules les sources présentes à **toutes** les stations de la tranche sont
    gardées ; l'intersection des `valid_time` se fait ensuite **par station**. Chaque source a
    ainsi, à chaque instant, une ligne par station présente : l'ETS additionne des tables de
    contingence sur les mêmes observations pour toutes les sources.
    """
    par_station: dict[tuple[str, str], set[str]] = {}
    for li in lignes:
        par_station.setdefault((li.lead_bin, li.station), set()).add(li.source)
    communes: dict[str, set[str]] = {}
    for (lbin, _), sources in par_station.items():
        communes[lbin] = communes[lbin] & sources if lbin in communes else set(sources)
    gardees = [li for li in lignes if li.source in communes[li.lead_bin]]
    return [replace(li, station=TOUTES) for li in pr.intersection(gardees)]


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{100 * x:.0f} %"


def formater(decisions: Sequence[DecisionPluie], debut: datetime, fin: datetime) -> str:
    """Bloc texte des décisions, précédé du bandeau obligatoire."""
    fmt = "%Y-%m-%d %H:%MZ"
    tete = [
        BANDEAU,
        f"Sélection pluie ({ALGORITHME}) — {pr.VARIABLE}, événement = cumul >= "
        f"{SEUIL_DECISION:g} mm — fenêtre {debut:{fmt}} → {fin:{fmt}} (UTC)",
        "Critère : ETS (plus grand = meilleur), différence appariée par bootstrap par blocs, "
        f"{bs.REPLICATS} tirages, p ajustées Benjamini-Hochberg sur toutes les comparaisons.",
    ]
    if not decisions:
        return "\n".join([*tete, "Aucune paire QC-valide commune sur la période."])
    blocs = []
    for d in decisions:
        tete_d = f"\n{d.station} · {d.lead_bin} h : "
        if d.statut == "selected":
            tete_d += f"retenue {d.retenue}"
        elif d.statut == "tied":
            tete_d += "ex æquo, aucune source ne se distingue"
        else:
            tete_d += "données insuffisantes"
        lignes = [tete_d]
        for c in d.candidats:
            marque = "*" if c.source == d.retenue else "-"
            score = "n/d" if c.ets is None else f"{c.ets:.3f}"
            lignes.append(
                f"    {marque} {c.source} : ETS = {score}  P(meilleur) = {_pct(c.p_meilleur)}"
                f"  N = {c.n}"
            )
        for x in d.comparaisons:
            df = x.difference
            if df.ic is None or df.d_ets is None:
                lignes.append(f"    {d.premier} vs {x.autre} : {df.statut}")
                continue
            p_bh = "—" if x.p_bh is None else f"{x.p_bh:.3g}"
            lignes.append(
                f"    {d.premier} vs {x.autre} : ΔETS = {df.d_ets:+.3f}  "
                f"IC95 % [{df.ic.bas:+.3f} ; {df.ic.haut:+.3f}]  p BH = {p_bh}  {df.statut}"
            )
        lignes.append(f"    Motif : {d.motif}")
        blocs.append("\n".join(lignes))
    return "\n".join([*tete, *blocs])
