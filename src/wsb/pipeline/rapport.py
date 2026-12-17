"""Rapport texte des métriques MVP (#62).

Les fournisseurs ne sont comparés que sur l'intersection exacte des échantillons : dans chaque
tranche d'échéance, une paire n'est retenue que si chaque source présente dans la tranche
dispose d'au moins une paire QC-valide à la même `(location, valid_time)`. Les métriques sont
celles du moteur #61 (`calculer_metriques`). Sans intervalle de confiance, le rapport porte un
bandeau interdisant toute conclusion de classement ; avec `incertitude` (#141), il affiche les
IC 95 % bootstrap par blocs et les différences appariées entre sources de chaque tranche,
avec le test de Diebold-Mariano HAC (#142) et la correction FDR de Benjamini-Hochberg sur les
paires de chaque tranche. Verdict : un gagnant seulement si l'IC bootstrap du ΔMAE exclut 0
**et** la p-valeur DM (perte absolue) ajustée BH est sous 5 %, dans le même sens ;
sinon `tied`.

Une station active sans date de mise en service (#158) n'a aucune paire exploitable : le
rapport l'annonce en `insufficient_data` au lieu de rester muet.
"""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import Connection, or_, select

from wsb.pipeline import appariement
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import diebold_mariano as dm
from wsb.pipeline.metriques import Metriques, calculer_metriques, erreur_circulaire
from wsb.schema import (
    LEAD_BINS,
    forecast_runs,
    forecasts,
    models,
    pairs,
    provider_models,
    providers,
    stations,
    uncertainty_floors,
    variables,
)

BANDEAU = "Sans intervalle de confiance : aucune conclusion de classement"
NOTE_FDR = (
    "Diebold-Mariano HAC (Newey-West, correction HLN) ; p ajustées Benjamini-Hochberg "
    "sur les paires de chaque tranche ; verdict = IC bootstrap et p BH < 5 %"
)
# Borne haute de l'échéance par tranche (troncature HAC) ; « 72+ » : 7 jours, par prudence.
HORIZON_TRANCHE = {
    "0-6": timedelta(hours=6),
    "6-24": timedelta(hours=24),
    "24-48": timedelta(hours=48),
    "48-72": timedelta(hours=72),
    "72+": timedelta(days=7),
}


@dataclass(frozen=True)
class Ligne:
    """Paire QC-valide : `source` = `fournisseur/modèle`, `error` = prévision - observation."""

    source: str
    lead_bin: str
    location_id: int
    valid_time: datetime
    error: float


@dataclass(frozen=True)
class LigneRapport:
    source: str
    lead_bin: str
    debut: datetime
    fin: datetime
    metriques: Metriques


def parser_duree(texte: str) -> timedelta:
    """`30d` → 30 jours, `12h` → 12 heures."""
    m = re.fullmatch(r"(\d+)([dh])", texte.strip())
    if m is None or int(m.group(1)) == 0:
        raise ValueError(f"durée invalide : {texte!r} (attendu par exemple 30d ou 12h)")
    n = int(m.group(1))
    return timedelta(days=n) if m.group(2) == "d" else timedelta(hours=n)


def resoudre_variable(conn: Connection, nom: str) -> tuple[int, str, bool]:
    """Résout un code exact, sinon un préfixe unique (`temperature` → `temperature_2m`)."""
    rows = conn.execute(
        select(variables.c.id, variables.c.code, variables.c.circular).where(
            or_(variables.c.code == nom, variables.c.code.startswith(nom + "_", autoescape=True))
        )
    ).all()
    exact = [r for r in rows if r.code == nom]
    retenues = exact or rows
    if len(retenues) != 1:
        codes = ", ".join(sorted(r.code for r in rows)) or "aucune"
        raise ValueError(f"variable {nom!r} introuvable ou ambiguë (candidates : {codes})")
    r = retenues[0]
    return int(r.id), str(r.code), bool(r.circular)


def stations_sans_mise_en_service(conn: Connection) -> list[str]:
    """Codes des stations actives dont `commissioned_on` n'est pas renseignée."""
    return list(
        conn.execute(
            select(stations.c.code)
            .where(stations.c.active, stations.c.commissioned_on.is_(None))
            .order_by(stations.c.code)
        ).scalars()
    )


def plancher_applicable(
    conn: Connection,
    variable_id: int,
    location_ids: Iterable[int],
    debut: datetime,
    fin: datetime,
) -> float | None:
    """Plancher d'incertitude (#168) applicable à `[debut, fin]` pour les stations des lieux.

    Une version vaut de son `valid_from` à la suivante ; la première vaut aussi pour le passé.
    Plusieurs versions ou stations sur la période : la plus grande (prudence). `None` si aucune
    station de ces lieux n'a de plancher pour la variable.
    """
    if debut.tzinfo is None or fin.tzinfo is None:
        raise ValueError("debut et fin doivent être horodatés avec fuseau (UTC)")
    lieux = sorted(set(location_ids))
    if not lieux:
        return None
    t = uncertainty_floors
    versions = conn.execute(
        select(t.c.station_id, t.c.valid_from, t.c.floor)
        .join(stations, stations.c.id == t.c.station_id)
        .where(t.c.variable_id == variable_id, stations.c.location_id.in_(lieux))
        .order_by(t.c.station_id, t.c.valid_from)
    ).all()
    retenus: list[float] = []
    for i, v in enumerate(versions):
        suivante = versions[i + 1] if i + 1 < len(versions) else None
        premiere = i == 0 or versions[i - 1].station_id != v.station_id
        fin_validite = (
            suivante.valid_from
            if suivante is not None and suivante.station_id == v.station_id
            else None
        )
        commence_avant_fin = premiere or v.valid_from <= fin
        finit_apres_debut = fin_validite is None or fin_validite > debut
        if commence_avant_fin and finit_apres_debut:
            retenus.append(float(v.floor))
    return max(retenus) if retenus else None


def modeles_sources(conn: Connection) -> dict[str, str | None]:
    """`fournisseur/modèle` → modèle numérique sous-jacent (`models.code`), None = inconnu."""
    rows = conn.execute(
        select(
            providers.c.code.label("provider"),
            provider_models.c.code.label("provider_model"),
            models.c.code.label("modele"),
        )
        .select_from(provider_models)
        .join(providers, providers.c.id == provider_models.c.provider_id)
        .outerjoin(models, models.c.id == provider_models.c.model_id)
    ).all()
    return {f"{r.provider}/{r.provider_model}": r.modele for r in rows}


def groupes_modeles(
    sources: Iterable[str], modeles: Mapping[str, str | None]
) -> list[tuple[str | None, list[str]]]:
    """Sources groupées par modèle sous-jacent (modèles connus triés, puis inconnu)."""
    groupes: dict[str | None, list[str]] = {}
    for src in sorted(set(sources)):
        groupes.setdefault(modeles.get(src), []).append(src)
    connus = sorted((m, s) for m, s in groupes.items() if m is not None)
    return [*connus, *([(None, groupes[None])] if None in groupes else [])]


def formater_modeles(sources: Iterable[str], modeles: Mapping[str, str | None]) -> list[str]:
    """Lignes « modèles sous-jacents » : partages et sources au modèle inconnu signalés."""
    sortie = [
        "Modèles sous-jacents (des sources du même modèle ne sont pas des avis indépendants) :"
    ]
    for modele, membres in groupes_modeles(sources, modeles):
        if modele is None:
            sortie.append(f"  modèle inconnu : {', '.join(membres)}")
        elif len(membres) > 1:
            sortie.append(f"  {modele} (partagé) : {', '.join(membres)}")
        else:
            sortie.append(f"  {modele} : {membres[0]}")
    return sortie


def charger_lignes(
    conn: Connection, variable_id: int, debut: datetime, fin: datetime, *, circulaire: bool
) -> list[Ligne]:
    """Paires QC-valides de la variable avec `debut <= valid_time <= fin` (bornes UTC)."""
    if debut.tzinfo is None or fin.tzinfo is None:
        raise ValueError("debut et fin doivent être horodatés avec fuseau (UTC)")
    rows = conn.execute(
        select(
            providers.c.code.label("provider"),
            provider_models.c.code.label("provider_model"),
            pairs.c.lead_bin,
            forecast_runs.c.location_id,
            pairs.c.valid_time,
            pairs.c.error,
        )
        .select_from(pairs)
        .join(forecasts, forecasts.c.id == pairs.c.forecast_id)
        .join(forecast_runs, forecast_runs.c.id == forecasts.c.run_id)
        .join(provider_models, provider_models.c.id == forecast_runs.c.provider_model_id)
        .join(providers, providers.c.id == provider_models.c.provider_id)
        .where(
            pairs.c.algorithm_version == appariement.ALGORITHME,
            pairs.c.qc_ok.is_(True),
            pairs.c.lead_bin.is_not(None),
            pairs.c.variable_id == variable_id,
            pairs.c.valid_time >= debut,
            pairs.c.valid_time <= fin,
        )
        .order_by(pairs.c.valid_time, pairs.c.forecast_id, pairs.c.observation_id)
    ).all()
    lignes = []
    for r in rows:
        source = f"{r.provider}/{r.provider_model}"
        e = float(r.error)
        if circulaire:  # normalisation défensive dans [-180°, 180°[
            e = erreur_circulaire(e, 0.0)
        lignes.append(Ligne(source, str(r.lead_bin), int(r.location_id), r.valid_time, e))
    return lignes


# Source arrêtée dans une tranche : sa dernière paire précède de plus de `RETARD_ARRET` la
# dernière paire de la source la plus récente de la tranche. Sans cette exclusion, une source
# arrêtée réduit l'intersection de toute la tranche à sa période d'activité (§12.4).
RETARD_ARRET = timedelta(days=7)


class PaireDatee(Protocol):
    """Ce que l'exclusion des sources arrêtées lit d'une paire (MAE ou pluie)."""

    @property
    def source(self) -> str: ...
    @property
    def lead_bin(self) -> str: ...
    @property
    def valid_time(self) -> datetime: ...


def sources_arretees[K](
    dernieres: Mapping[K, datetime], retard: timedelta = RETARD_ARRET
) -> set[K]:
    """Clés dont la dernière paire précède de plus de `retard` la plus récente de toutes."""
    if not dernieres:
        return set()
    recente = max(dernieres.values())
    return {k for k, t in dernieres.items() if t < recente - retard}


def exclure_arretees[L: PaireDatee](
    lignes: Sequence[L], retard: timedelta = RETARD_ARRET
) -> tuple[list[L], dict[str, dict[str, datetime]]]:
    """Retire, par tranche, les paires des sources arrêtées (avant l'intersection).

    Renvoie les lignes gardées et, par tranche, la dernière paire de chaque source exclue.
    """
    dernieres: dict[str, dict[str, datetime]] = {}
    for li in lignes:
        par_source = dernieres.setdefault(li.lead_bin, {})
        if li.source not in par_source or li.valid_time > par_source[li.source]:
            par_source[li.source] = li.valid_time
    exclues: dict[str, dict[str, datetime]] = {}
    for lead_bin, par_source in dernieres.items():
        arretees = sources_arretees(par_source, retard)
        if arretees:
            exclues[lead_bin] = {s: par_source[s] for s in sorted(arretees)}
    gardees = [li for li in lignes if li.source not in exclues.get(li.lead_bin, {})]
    return gardees, exclues


def note_arretees(exclues: Mapping[str, datetime]) -> str | None:
    """Mention des sources exclues d'une tranche, pour le motif journalisé ; `None` sans."""
    if not exclues:
        return None
    return "sources arrêtées exclues : " + ", ".join(
        f"{s} (dernière paire {t:%Y-%m-%d})" for s, t in sorted(exclues.items())
    )


def intersection(lignes: Sequence[Ligne]) -> list[Ligne]:
    """Garde, par tranche, les `(location, valid_time)` couverts par toutes ses sources."""
    sources: dict[str, set[str]] = {}
    couverture: dict[tuple[str, int, datetime], set[str]] = {}
    for li in lignes:
        sources.setdefault(li.lead_bin, set()).add(li.source)
        couverture.setdefault((li.lead_bin, li.location_id, li.valid_time), set()).add(li.source)
    return [
        li
        for li in lignes
        if couverture[(li.lead_bin, li.location_id, li.valid_time)] == sources[li.lead_bin]
    ]


def construire_rapport(lignes: Sequence[Ligne]) -> list[LigneRapport]:
    """Métriques par `(source, lead_bin)` sur l'intersection des échantillons."""
    groupes: dict[tuple[str, str], list[Ligne]] = {}
    for li in intersection(lignes):
        groupes.setdefault((li.source, li.lead_bin), []).append(li)
    ordre = {b: i for i, b in enumerate(LEAD_BINS)}
    cles = sorted(groupes, key=lambda k: (ordre.get(k[1], len(ordre)), k[0]))
    return [
        LigneRapport(
            source=src,
            lead_bin=lbin,
            debut=min(li.valid_time for li in groupes[(src, lbin)]),
            fin=max(li.valid_time for li in groupes[(src, lbin)]),
            metriques=calculer_metriques([li.error for li in groupes[(src, lbin)]]),
        )
        for src, lbin in cles
    ]


@dataclass(frozen=True)
class ComparaisonDM:
    """DM (pertes absolue et quadratique), p ajustées BH dans la tranche, verdict combiné."""

    absolue: dm.ResultatDM
    quadratique: dm.ResultatDM
    p_bh_absolue: float | None
    p_bh_quadratique: float | None
    verdict: bs.StatutDifference


def verdict(d: bs.Difference, p_bh: float | None, d_moyen_dm: float | None) -> bs.StatutDifference:
    """Gagnant si l'IC bootstrap le désigne, `p_BH < 5 %` et le DM va dans le même sens.

    Le bootstrap pondère par le nombre de paires par instant, le DM non : avec des effectifs
    inégaux par instant ils peuvent diverger de signe ; on répond alors `tied`.
    """
    if d.statut == "insufficient_data" or p_bh is None or d_moyen_dm is None:
        return "insufficient_data"
    if d.statut == "tied" or p_bh >= dm.SEUIL:
        return "tied"
    meme_sens = (d_moyen_dm < 0) if d.statut == "a_meilleur" else (d_moyen_dm > 0)
    return d.statut if meme_sens else "tied"


@dataclass(frozen=True)
class Incertitude:
    """IC par `(source, lead_bin)` et différences appariées `A - B` par tranche."""

    cellules: dict[tuple[str, str], bs.IntervallesCellule]
    comparaisons: list[tuple[str, str, str, bs.Difference]]  # (lead_bin, A, B, différence)
    tests: dict[tuple[str, str, str], ComparaisonDM]  # (lead_bin, A, B) → DM, BH, verdict
    replicats: int
    graine: int
    plancher: float
    origine_plancher: str = "fourni par l'appelant"


def construire_incertitude(
    lignes: Sequence[Ligne],
    *,
    replicats: int = bs.REPLICATS,
    graine: int = bs.GRAINE,
    plancher: float = 0.0,
) -> Incertitude:
    """Bootstrap par blocs sur l'intersection : IC par cellule et paires de sources par tranche.

    `plancher` : plancher d'incertitude de la station (unité de la variable) ; un écart de MAE
    plus petit donne `tied`. Lu en base par l'appelant (`plancher_applicable`, #168).
    """
    if plancher < 0:
        raise ValueError("le plancher d'incertitude doit être positif ou nul")
    groupes: dict[tuple[str, str], list[Ligne]] = {}
    for li in intersection(lignes):
        groupes.setdefault((li.source, li.lead_bin), []).append(li)

    def temps(cle: tuple[str, str]) -> list[datetime]:
        return [li.valid_time for li in groupes[cle]]

    def erreurs(cle: tuple[str, str]) -> list[float]:
        return [li.error for li in groupes[cle]]

    cellules = {
        cle: bs.intervalles(temps(cle), erreurs(cle), replicats=replicats, graine=graine)
        for cle in groupes
    }
    ordre = {b: i for i, b in enumerate(LEAD_BINS)}
    comparaisons = []
    for lbin in sorted({b for _, b in groupes}, key=lambda b: (ordre.get(b, len(ordre)), b)):
        sources = sorted(s for s, b in groupes if b == lbin)
        for i, a in enumerate(sources):
            for b in sources[i + 1 :]:
                ca, cb = (a, lbin), (b, lbin)
                d = bs.difference_appariee(
                    temps(ca),
                    erreurs(ca),
                    temps(cb),
                    erreurs(cb),
                    replicats=replicats,
                    graine=graine,
                    plancher_incertitude=plancher,
                )
                comparaisons.append((lbin, a, b, d))
    return Incertitude(
        cellules, comparaisons, _tests_dm(comparaisons, temps, erreurs), replicats, graine, plancher
    )


def _tests_dm(
    comparaisons: Sequence[tuple[str, str, str, bs.Difference]],
    temps: Callable[[tuple[str, str]], list[datetime]],
    erreurs: Callable[[tuple[str, str]], list[float]],
) -> dict[tuple[str, str, str], ComparaisonDM]:
    """DM par paire, puis BH sur la famille des paires testables de chaque tranche."""
    bruts: dict[tuple[str, str, str], tuple[dm.ResultatDM, dm.ResultatDM]] = {}
    for lbin, a, b, _ in comparaisons:
        ca, cb = (a, lbin), (b, lbin)
        horizon = HORIZON_TRANCHE.get(lbin, max(HORIZON_TRANCHE.values()))
        bruts[(lbin, a, b)] = (
            dm.diebold_mariano(
                temps(ca), erreurs(ca), temps(cb), erreurs(cb), horizon=horizon, perte="absolue"
            ),
            dm.diebold_mariano(
                temps(ca), erreurs(ca), temps(cb), erreurs(cb), horizon=horizon, perte="quadratique"
            ),
        )
    ajustees: dict[tuple[tuple[str, str, str], int], float] = {}
    for lbin in {cle[0] for cle in bruts}:
        for i in (0, 1):
            famille = [
                (cle, p)
                for cle, r in bruts.items()
                if cle[0] == lbin and (p := r[i].p_valeur) is not None
            ]
            p_bh = dm.benjamini_hochberg([p for _, p in famille])
            ajustees.update({(cle, i): q for (cle, _), q in zip(famille, p_bh, strict=True)})
    differences = {(lbin, a, b): d for lbin, a, b, d in comparaisons}
    return {
        cle: ComparaisonDM(
            absolue=r_abs,
            quadratique=r_quad,
            p_bh_absolue=ajustees.get((cle, 0)),
            p_bh_quadratique=ajustees.get((cle, 1)),
            verdict=verdict(differences[cle], ajustees.get((cle, 0)), r_abs.d_moyen),
        )
        for cle, (r_abs, r_quad) in bruts.items()
    }


def _fmt_ic(i: bs.Intervalle | None, signe: str = "") -> str:
    return "—" if i is None else f"[{i.bas:{signe}.3f}, {i.haut:{signe}.3f}]"


def _tableau(entetes: Sequence[str], corps: Sequence[Sequence[str]], droite: set[int]) -> list[str]:
    largeurs = [max(len(r[i]) for r in (entetes, *corps)) for i in range(len(entetes))]

    def ligne(cols: Sequence[str]) -> str:
        return "  ".join(
            c.rjust(w) if i in droite else c.ljust(w)
            for i, (c, w) in enumerate(zip(cols, largeurs, strict=True))
        ).rstrip()

    return [ligne(entetes), ligne(["-" * w for w in largeurs])] + [ligne(r) for r in corps]


def formater(
    lignes: Sequence[LigneRapport],
    variable: str,
    debut: datetime,
    fin: datetime,
    incertitude: Incertitude | None = None,
    sans_mise_en_service: Sequence[str] = (),
    modeles: Mapping[str, str | None] | None = None,
) -> str:
    """Tableau texte ; sans `incertitude`, précédé du bandeau « aucune conclusion ».

    Avec `modeles`, une section regroupe les sources par modèle sous-jacent (#210).
    """
    fmt = "%Y-%m-%d %H:%MZ"
    if incertitude is None:
        premiere = BANDEAU
    else:
        premiere = (
            f"IC {round(100 * bs.NIVEAU)} % : bootstrap circulaire par blocs "
            "(≥ 24 h, Politis-White), "
            f"percentile, B = {incertitude.replicats}, graine = {incertitude.graine}"
        )
    tete = [
        premiere,
        f"Variable {variable} — fenêtre {debut:{fmt}} → {fin:{fmt}} (UTC), "
        "intersection des valid_time par tranche",
        *(
            f"Station {code} : insufficient_data (date de mise en service non renseignée, "
            "aucune paire exploitable)"
            for code in sans_mise_en_service
        ),
    ]
    if not lignes:
        return "\n".join([*tete, "Aucune paire QC-valide commune sur la période."])
    entetes = ("fournisseur/modèle", "lead_bin", "N", "MAE", "ME", "RMSE", "période (UTC)")
    corps = [
        (
            li.source,
            li.lead_bin,
            str(li.metriques.n),
            f"{li.metriques.mae:.3f}",
            f"{li.metriques.me:+.3f}",
            f"{li.metriques.rmse:.3f}",
            f"{li.debut:{fmt}} → {li.fin:{fmt}}",
        )
        for li in lignes
    ]
    sortie = [*tete, "", *_tableau(entetes, corps, {2, 3, 4, 5})]
    if modeles is not None:
        sortie += ["", *formater_modeles((li.source for li in lignes), modeles)]
    if incertitude is None:
        return "\n".join(sortie)

    corps_ic = []
    for li in lignes:
        c = incertitude.cellules[(li.source, li.lead_bin)]
        corps_ic.append(
            (
                li.source,
                li.lead_bin,
                c.statut,
                "—" if c.bloc is None else str(c.bloc),
                _fmt_ic(c.mae),
                _fmt_ic(c.me, "+"),
                _fmt_ic(c.rmse),
            )
        )
    entetes_ic = ("fournisseur/modèle", "lead_bin", "statut", "bloc", "IC MAE", "IC ME", "IC RMSE")
    sortie += ["", *_tableau(entetes_ic, corps_ic, {3})]

    if incertitude.comparaisons:

        def p_fmt(p: float | None) -> str:
            return "—" if p is None else f"{p:.3f}"

        corps_d = []
        for lbin, a, b, d in incertitude.comparaisons:
            t = incertitude.tests[(lbin, a, b)]
            corps_d.append(
                (
                    lbin,
                    f"{a} - {b}",
                    str(d.n_instants),
                    t.verdict,
                    "—" if d.d_mae is None else f"{d.d_mae:+.3f}",
                    _fmt_ic(d.ic_mae, "+"),
                    "—" if t.absolue.statistique is None else f"{t.absolue.statistique:+.2f}",
                    p_fmt(t.absolue.p_valeur),
                    p_fmt(t.p_bh_absolue),
                    p_fmt(t.p_bh_quadratique),
                )
            )
        entetes_d = (
            "lead_bin",
            "A - B",
            "instants",
            "verdict",
            "ΔMAE",
            "IC ΔMAE",
            "DM |e|",
            "p |e|",
            "p BH |e|",
            "p BH e²",
        )
        note_plancher = (
            f"Plancher d'incertitude de la station : {incertitude.plancher:g} "
            f"({incertitude.origine_plancher} ; écart de MAE en deçà → tied)"
            if incertitude.plancher > 0
            else "Plancher d'incertitude de la station non fourni : verdict sans plancher"
        )
        sortie += ["", NOTE_FDR, note_plancher, *_tableau(entetes_d, corps_d, {2, 4, 6, 7, 8, 9})]
    return "\n".join(sortie)
