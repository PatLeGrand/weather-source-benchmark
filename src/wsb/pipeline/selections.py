"""Journal des décisions de sélection (#200), en ajout seul.

Types partagés : la règle de sélection (#199) produit des `Decision`, le job hebdomadaire
(#202) les journalise avec `journaliser`, l'API (#203) lit `dernieres_decisions`.

Une décision porte sur une cellule (variable, tranche d'échéance, fenêtre) et une période :
- `selected` : une source retenue, avec sa P(meilleur) ;
- `tied` : au moins deux sources indiscernables, aucune retenue ;
- `insufficient_data` : pas assez de paires pour conclure, aucune retenue.
Chaque candidat garde son MAE, l'IC 95 % du MAE et sa P(meilleur). Pas de conclusion de
classement sans IC : en `selected` et `tied`, chaque candidat a son IC et sa P(meilleur).

La table est en ajout seul : un recalcul ajoute une décision, il ne réécrit jamais l'ancienne.
La décision courante d'une cellule est la plus récente (`decide_le`, puis `id`). Les contrôles
ci-dessous doublent les contraintes de la table pour échouer avant l'écriture, avec un message
clair. Tous les instants sont en UTC.
"""

import math
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime, timedelta
from typing import Literal, cast, get_args

from sqlalchemy import Connection, RowMapping, insert, select
from sqlalchemy.dialects.postgresql import distinct_on

from wsb import schema as s

Statut = Literal["selected", "tied", "insufficient_data"]
assert get_args(Statut) == s.STATUTS_SELECTION


@dataclass(frozen=True)
class Candidat:
    """Une source comparée dans la cellule. IC et P(meilleur) absents sous l'effectif minimal."""

    provider_model_id: int
    n: int
    mae: float | None
    mae_ci_low: float | None
    mae_ci_high: float | None
    p_meilleur: float | None

    def __post_init__(self) -> None:
        if self.n < 0:
            raise ValueError(f"candidat {self.provider_model_id} : n négatif")
        for nom in ("mae", "mae_ci_low", "mae_ci_high", "p_meilleur"):
            v = getattr(self, nom)
            if v is not None and not math.isfinite(v):
                raise ValueError(f"candidat {self.provider_model_id} : {nom} non fini")
        if self.mae is not None and self.mae < 0:
            raise ValueError(f"candidat {self.provider_model_id} : MAE négatif")
        if (self.mae_ci_low is None) != (self.mae_ci_high is None):
            raise ValueError(f"candidat {self.provider_model_id} : IC incomplet")
        if self.mae_ci_low is not None:
            if self.mae is None:
                raise ValueError(f"candidat {self.provider_model_id} : IC sans MAE")
            assert self.mae_ci_high is not None
            if self.mae_ci_low > self.mae_ci_high:
                raise ValueError(f"candidat {self.provider_model_id} : bornes d'IC inversées")
        if self.p_meilleur is not None and not 0 <= self.p_meilleur <= 1:
            raise ValueError(f"candidat {self.provider_model_id} : P(meilleur) hors [0, 1]")

    @property
    def comparable(self) -> bool:
        """MAE, IC et P(meilleur) présents : la source peut entrer dans un classement."""
        return self.mae_ci_low is not None and self.p_meilleur is not None


def _verifier_utc(nom: str, t: datetime) -> None:
    if t.tzinfo is None or t.utcoffset() != timedelta(0):
        raise ValueError(f"{nom} doit être un instant UTC (tzinfo UTC)")


@dataclass(frozen=True)
class Decision:
    """Une décision pour une cellule et une période, prête à journaliser."""

    variable_id: int
    lead_bin: str
    fenetre: str
    period_start: datetime
    period_end: datetime
    status: Statut
    provider_model_id: int | None
    p_meilleur: float | None
    candidats: tuple[Candidat, ...]
    motif: str
    algorithm_version: str
    decide_le: datetime
    valide_jusqu_au: datetime
    # Hystérésis (#201) : source retenue par la règle sur la période, la source précédente
    # étant maintenue. Mot-clé seul, pour rester après les champs des sous-classes.
    challenger_id: int | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if self.lead_bin not in s.LEAD_BINS:
            raise ValueError(f"tranche d'échéance inconnue : {self.lead_bin!r}")
        if self.fenetre not in s.FENETRES_DECISION:
            raise ValueError(f"fenêtre non décidable : {self.fenetre!r}")
        if self.status not in s.STATUTS_SELECTION:
            raise ValueError(f"statut inconnu : {self.status!r}")
        if not self.motif.strip():
            raise ValueError("motif vide")
        if not self.algorithm_version.strip():
            raise ValueError("algorithm_version vide")
        for nom in ("period_start", "period_end", "decide_le", "valide_jusqu_au"):
            _verifier_utc(nom, getattr(self, nom))
        if not self.period_start < self.period_end:
            raise ValueError("période vide ou inversée")
        if self.decide_le < self.period_end:
            raise ValueError("décision antérieure à la fin de sa période")
        if self.valide_jusqu_au <= self.decide_le:
            raise ValueError("valide_jusqu_au doit suivre decide_le")
        sources = [c.provider_model_id for c in self.candidats]
        if len(set(sources)) != len(sources):
            raise ValueError("source en double parmi les candidats")
        self._verifier_statut()
        self._verifier_challenger()

    def _verifier_statut(self) -> None:
        if (self.status == "selected") != (self.provider_model_id is not None):
            raise ValueError("une source est retenue si et seulement si le statut est selected")
        if (self.provider_model_id is None) != (self.p_meilleur is None):
            raise ValueError("P(meilleur) accompagne la source retenue, et elle seule")
        if self.status == "insufficient_data":
            return
        if not all(c.comparable for c in self.candidats):
            raise ValueError(f"{self.status} : chaque candidat doit avoir son IC et P(meilleur)")
        if self.status == "tied":
            if len(self.candidats) < 2:
                raise ValueError("tied : au moins deux candidats")
            return
        retenu = next(
            (c for c in self.candidats if c.provider_model_id == self.provider_model_id), None
        )
        if retenu is None:
            raise ValueError("la source retenue doit figurer parmi les candidats")
        if retenu.p_meilleur != self.p_meilleur:
            raise ValueError("P(meilleur) différente de celle du candidat retenu")

    def _verifier_challenger(self) -> None:
        if self.challenger_id is None:
            return
        if self.status != "selected":
            raise ValueError("challenger seulement sur une source retenue (selected)")
        if self.challenger_id == self.provider_model_id:
            raise ValueError("le challenger doit différer de la source retenue")
        if all(c.provider_model_id != self.challenger_id for c in self.candidats):
            raise ValueError("le challenger doit figurer parmi les candidats")


@dataclass(frozen=True)
class DecisionJournalisee(Decision):
    """Décision lue dans le journal, avec son identifiant."""

    id: int


def journaliser(conn: Connection, decision: Decision) -> int:
    """Ajoute la décision au journal (jamais de mise à jour) et renvoie son identifiant."""
    valeurs = {f.name: getattr(decision, f.name) for f in fields(Decision)}
    valeurs["candidats"] = [asdict(c) for c in decision.candidats]
    ident = conn.execute(
        insert(s.selections).values(valeurs).returning(s.selections.c.id)
    ).scalar_one()
    return cast(int, ident)


def _lire(ligne: RowMapping) -> DecisionJournalisee:
    valeurs = dict(ligne)
    # Indépendant du fuseau de la session (connexion ouverte sans `create_engine_utc`).
    for nom in ("period_start", "period_end", "decide_le", "valide_jusqu_au"):
        valeurs[nom] = valeurs[nom].astimezone(UTC)
    valeurs["candidats"] = tuple(Candidat(**c) for c in valeurs["candidats"])
    return DecisionJournalisee(**valeurs)


def dernieres_decisions(
    conn: Connection,
    *,
    variable_id: int | None = None,
    lead_bin: str | None = None,
    fenetre: str | None = None,
    algorithm_version: str | None = None,
    au: datetime | None = None,
) -> list[DecisionJournalisee]:
    """Dernière décision de chaque cellule, triée par variable, tranche et fenêtre.

    Filtres facultatifs ; `au` (UTC) relit le journal tel qu'il était à cet instant (décisions
    prises jusqu'à `au` inclus). Les décisions expirées (`valide_jusqu_au`) sont renvoyées
    aussi : à l'appelant de juger de leur fraîcheur.
    """
    t = s.selections
    cellule = (t.c.variable_id, t.c.lead_bin, t.c.fenetre)
    requete = (
        select(t).ext(distinct_on(*cellule)).order_by(*cellule, t.c.decide_le.desc(), t.c.id.desc())
    )
    if variable_id is not None:
        requete = requete.where(t.c.variable_id == variable_id)
    if lead_bin is not None:
        requete = requete.where(t.c.lead_bin == lead_bin)
    if fenetre is not None:
        requete = requete.where(t.c.fenetre == fenetre)
    if algorithm_version is not None:
        requete = requete.where(t.c.algorithm_version == algorithm_version)
    if au is not None:
        _verifier_utc("au", au)
        requete = requete.where(t.c.decide_le <= au)
    return [_lire(ligne) for ligne in conn.execute(requete).mappings()]


def derniere_decision(
    conn: Connection,
    variable_id: int,
    lead_bin: str,
    fenetre: str,
    *,
    algorithm_version: str | None = None,
    au: datetime | None = None,
) -> DecisionJournalisee | None:
    """Dernière décision d'une cellule, ou None si elle n'a jamais été décidée."""
    lignes = dernieres_decisions(
        conn,
        variable_id=variable_id,
        lead_bin=lead_bin,
        fenetre=fenetre,
        algorithm_version=algorithm_version,
        au=au,
    )
    return lignes[0] if lignes else None
