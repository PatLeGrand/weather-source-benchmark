"""Critère de sortie de la phase 2 (#211) : « une conclusion défendable avec IC sur ≥ 3 mois ».

Équivalent de #69 pour la phase 2. Lit le journal des décisions (#200, #202) et les dates de mise
en service ; ne recalcule aucun score et n'écrit rien.

Une cellule (variable, tranche d'échéance, fenêtre) porte une conclusion défendable si sa
dernière décision :
- est encore valide (`valide_jusqu_au` non dépassé) ;
- est `selected`, donc avec l'IC 95 % du MAE et la P(meilleur) de chaque candidat (#199) ;
- n'est pas une source maintenue par l'hystérésis alors qu'un challenger l'a battue sur la
  période (#201) : la conclusion de la période ne la désigne pas ;
- repose sur au moins `DUREE_MIN` de données : de la mise en service de la station (ou du début
  de la période, si plus tard) à la fin de la période.

Le critère est atteint dès qu'une cellule porte une conclusion défendable. Les scores agrègent
les stations (pas de dimension station dans le journal) : par prudence, la durée part de la
mise en service la plus récente, pour que chaque station agrégée ait au moins `DUREE_MIN`.
Une station sans date n'a aucune paire exploitable (#158) et n'entre pas dans le calcul.
La durée est calendaire : une panne de collecte dans la période n'est pas déduite ; le
garde-fou sur l'effectif reste `N_MIN` paires, exigé par le statut `selected`.
Ce n'est pas une conclusion saisonnière ni annuelle (12 mois, §15.1). Tout est en UTC.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import Connection, select

from wsb import schema as s
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import selection_hebdo
from wsb.pipeline.selections import Candidat, DecisionJournalisee, dernieres_decisions

DUREE_MIN = timedelta(days=90)  # « ≥ 3 mois » (architecture §16, phase 2)
CRITERE = "une conclusion défendable avec IC sur ≥ 3 mois"


@dataclass(frozen=True)
class Station:
    code: str
    mise_en_service: date | None


@dataclass(frozen=True)
class Cellule:
    """Une décision courante et ce qui lui manque pour être une conclusion défendable."""

    decision: DecisionJournalisee
    couverture: timedelta
    manques: tuple[str, ...]

    @property
    def defendable(self) -> bool:
        return not self.manques


@dataclass(frozen=True)
class Bilan:
    maintenant: datetime
    stations: tuple[Station, ...]
    cellules: tuple[Cellule, ...]
    atteint_le: datetime | None  # première date possible du critère par la durée seule

    @property
    def atteint(self) -> bool:
        return any(c.defendable for c in self.cellules)


def _minuit(jour: date) -> datetime:
    return datetime.combine(jour, time(), UTC)


def _jours(d: timedelta) -> int:
    return int(d.total_seconds() // 86400)


def couverture(decision: DecisionJournalisee, debut_service: datetime | None) -> timedelta:
    """Durée de données de la période : de max(début de période, mise en service) à sa fin."""
    if debut_service is None:
        return timedelta(0)
    debut = max(decision.period_start, debut_service)
    return max(decision.period_end - debut, timedelta(0))


def _manques(
    d: DecisionJournalisee,
    couvert: timedelta,
    debut_service: datetime | None,
    maintenant: datetime,
    sources: dict[int, str],
) -> tuple[str, ...]:
    manques: list[str] = []
    if d.valide_jusqu_au < maintenant:
        manques.append(f"décision expirée le {d.valide_jusqu_au:%Y-%m-%d %H:%M} UTC")
    if d.status == "insufficient_data":
        manques.append(f"données insuffisantes : {d.motif}")
    elif d.status == "tied":
        manques.append(f"IC chevauchants, sources ex æquo : {d.motif}")
    elif d.challenger_id is not None:
        nom = sources.get(d.challenger_id, str(d.challenger_id))
        manques.append(f"source maintenue par hystérésis, battue sur la période par {nom}")
    if debut_service is None:
        manques.append("aucune station avec une date de mise en service")
    elif couvert < DUREE_MIN:
        reste = math.ceil((DUREE_MIN - couvert) / timedelta(days=1))
        manques.append(
            f"{_jours(couvert)} jours de données sur {_jours(DUREE_MIN)} "
            f"(encore {reste} jour{'s' if reste > 1 else ''})"
        )
    return tuple(manques)


def evaluer(
    decisions: Sequence[DecisionJournalisee],
    stations: Sequence[Station],
    maintenant: datetime,
    sources: dict[int, str],
) -> Bilan:
    """Bilan pur : chaque décision courante, sa durée couverte et ce qui lui manque."""
    if maintenant.tzinfo is None or maintenant.utcoffset() != timedelta(0):
        raise ValueError("maintenant doit être un instant UTC")
    dates = [st.mise_en_service for st in stations if st.mise_en_service is not None]
    debut_service = _minuit(max(dates)) if dates else None  # la plus récente : prudent
    cellules = tuple(
        Cellule(
            decision=d,
            couverture=(c := couverture(d, debut_service)),
            manques=_manques(d, c, debut_service, maintenant, sources),
        )
        for d in decisions
    )
    return Bilan(
        maintenant=maintenant,
        stations=tuple(stations),
        cellules=cellules,
        atteint_le=debut_service + DUREE_MIN if debut_service is not None else None,
    )


@dataclass(frozen=True)
class Noms:
    """Libellés d'affichage : codes des variables et `fournisseur/modèle` des sources."""

    variables: dict[int, str]
    sources: dict[int, str]


def charger(conn: Connection, maintenant: datetime) -> tuple[Bilan, Noms]:
    """Stations actives et dernières décisions du job hebdomadaire prises jusqu'à `maintenant`."""
    stations = [
        Station(code=r.code, mise_en_service=r.commissioned_on)
        for r in conn.execute(
            select(s.stations.c.code, s.stations.c.commissioned_on)
            .where(s.stations.c.active)
            .order_by(s.stations.c.code)
        )
    ]
    decisions = dernieres_decisions(
        conn, algorithm_version=selection_hebdo.ALGORITHME, au=maintenant
    )
    variables = {v.id: v.code for v in conn.execute(select(s.variables.c.id, s.variables.c.code))}
    sources = selection_hebdo.journal_noms(conn)
    return evaluer(decisions, stations, maintenant, sources), Noms(variables, sources)


def _ic(c: Candidat, nom: str) -> str:
    return (
        f"{nom} MAE {c.mae:.2f} IC95 % [{c.mae_ci_low:.2f} ; {c.mae_ci_high:.2f}] "
        f"P(meilleur) {100 * (c.p_meilleur or 0.0):.0f} % N {c.n}"
    )


def _conclusion(d: DecisionJournalisee, sources: dict[int, str]) -> str:
    """Résultat d'une décision ; un MAE n'est cité qu'avec son IC (aucune conclusion sans IC)."""
    if d.status == "insufficient_data":
        n = max((c.n for c in d.candidats), default=0)
        return f"données insuffisantes (N max {n}, minimum {bs.N_MIN})"
    comparables = sorted(
        (c for c in d.candidats if c.comparable), key=lambda c: (c.mae is None, c.mae or 0.0)
    )
    if d.status == "tied":
        noms = " ; ".join(_ic(c, sources[c.provider_model_id]) for c in comparables[:2])
        return f"ex æquo : {noms}"
    retenu = next(c for c in d.candidats if c.provider_model_id == d.provider_model_id)
    return f"retenue {_ic(retenu, sources[retenu.provider_model_id])}"


def formater(bilan: Bilan, noms: Noms) -> str:
    """Rapport texte, une ligne d'état par cellule puis le verdict."""
    lignes = [
        f"Critère de sortie de la phase 2 : {CRITERE}.",
        f"Au {bilan.maintenant:%Y-%m-%d %H:%M} UTC.",
        "",
        "Stations actives :",
    ]
    if not bilan.stations:
        lignes.append("  aucune")
    for st in bilan.stations:
        if st.mise_en_service is None:
            lignes.append(f"  {st.code} : pas de date de mise en service, aucune paire exploitable")
        else:
            jours = _jours(bilan.maintenant - _minuit(st.mise_en_service))
            lignes.append(
                f"  {st.code} : en service depuis le {st.mise_en_service:%Y-%m-%d} ({jours} jours)"
            )
    lignes.append("")
    if not bilan.cellules:
        lignes.append(
            "Aucune décision journalisée : le job hebdomadaire `selections` n'a pas encore tourné."
        )
    for c in bilan.cellules:
        d = c.decision
        variable = noms.variables.get(d.variable_id, str(d.variable_id))
        etat = "DÉFENDABLE" if c.defendable else "non"
        lignes.append(
            f"[{etat}] {variable} {d.lead_bin} h, fenêtre {d.fenetre} : "
            f"période {d.period_start:%Y-%m-%d} → {d.period_end:%Y-%m-%d} UTC, "
            f"{_jours(c.couverture)} jours couverts"
        )
        lignes.append(f"    {_conclusion(d, noms.sources)}")
        for m in c.manques:
            lignes.append(f"    manque : {m}")
    lignes.append("")
    if bilan.atteint:
        n = sum(c.defendable for c in bilan.cellules)
        lignes.append(f"Critère ATTEINT : {n} conclusion(s) défendable(s) avec IC sur ≥ 3 mois.")
    else:
        lignes.append("Critère NON ATTEINT.")
        if bilan.atteint_le is not None and bilan.maintenant < bilan.atteint_le:
            lignes.append(
                f"  Durée : 3 mois de données au plus tôt le {bilan.atteint_le:%Y-%m-%d} UTC."
            )
        statuts = [c.decision.status for c in bilan.cellules]
        if statuts:
            lignes.append(
                f"  Décisions courantes : {statuts.count('selected')} selected, "
                f"{statuts.count('tied')} tied, {statuts.count('insufficient_data')} "
                "insufficient_data."
            )
    lignes.append(
        "Pas une conclusion saisonnière ni annuelle : celles-ci demandent 12 mois de données."
    )
    return "\n".join(lignes)
