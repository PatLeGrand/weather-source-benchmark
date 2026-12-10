"""Journal des décisions de sélection (#200), en ajout seul.

Types partagés : la règle de sélection (#199) produit des `Decision`, le job hebdomadaire
(#202) les journalise avec `journaliser`, l'API (#203) lit `dernieres_decisions`.

Une décision porte sur une cellule (variable, tranche d'échéance, fenêtre) et une période :
- `selected` : une source retenue, avec sa P(meilleur) ;
- `tied` : au moins deux sources indiscernables, aucune retenue ;
- `insufficient_data` : pas assez de paires pour conclure, aucune retenue.
`score` dit ce qui départage les candidats (#257) : `mae` (plus petit = meilleur ; chaque
candidat garde son MAE, l'IC 95 % du MAE et sa P(meilleur)) ou `ets` au seuil `seuil` en mm,
pour la pluie (plus grand = meilleur ; chaque candidat garde son ETS et sa P(meilleur), et
chaque source autre que le premier la différence appariée au premier, son IC 95 % et sa p BH).
Pas de conclusion de classement sans IC : en `selected` et `tied`, chaque candidat a son IC et
sa P(meilleur).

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
Score = Literal["mae", "ets"]
assert get_args(Score) == s.SCORES_SELECTION


@dataclass(frozen=True)
class Candidat:
    """Une source comparée dans la cellule. IC et P(meilleur) absents sous l'effectif minimal.

    Décision au MAE : `mae` et son IC 95 %. Décision à l'ETS (#257, pluie) : `ets`, et pour
    chaque source autre que le premier (plus grand ETS) la différence appariée
    `d_ets = ETS_premier - ETS_source`, son IC 95 % et sa p-valeur ajustée BH (`p_bh`).
    """

    provider_model_id: int
    n: int
    mae: float | None
    mae_ci_low: float | None
    mae_ci_high: float | None
    p_meilleur: float | None
    ets: float | None = None
    d_ets: float | None = None
    d_ets_ci_low: float | None = None
    d_ets_ci_high: float | None = None
    p_bh: float | None = None

    def __post_init__(self) -> None:
        if self.n < 0:
            raise ValueError(f"candidat {self.provider_model_id} : n négatif")
        for nom in (*_CHAMPS_MAE, "p_meilleur", *_CHAMPS_ETS):
            v = getattr(self, nom)
            if v is not None and not math.isfinite(v):
                raise ValueError(f"candidat {self.provider_model_id} : {nom} non fini")
        self._verifier_ets()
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

    def _verifier_ets(self) -> None:
        ident = self.provider_model_id
        # Tolérance : un ETS égal à -1/3 ou 1 peut sortir de ses bornes d'un arrondi.
        if self.ets is not None and not -1 / 3 - 1e-9 <= self.ets <= 1 + 1e-9:
            raise ValueError(f"candidat {ident} : ETS hors [-1/3, 1]")
        if (self.d_ets_ci_low is None) != (self.d_ets_ci_high is None):
            raise ValueError(f"candidat {ident} : IC du ΔETS incomplet")
        if self.d_ets_ci_low is not None:
            if self.d_ets is None or self.ets is None:
                raise ValueError(f"candidat {ident} : IC du ΔETS sans ΔETS ni ETS")
            assert self.d_ets_ci_high is not None
            if self.d_ets_ci_low > self.d_ets_ci_high:
                raise ValueError(f"candidat {ident} : bornes de l'IC du ΔETS inversées")
        if self.p_bh is not None and not 0 <= self.p_bh <= 1:
            raise ValueError(f"candidat {ident} : p BH hors [0, 1]")

    @property
    def comparable(self) -> bool:
        """Score, IC et P(meilleur) présents : la source peut entrer dans un classement.

        MAE : IC du MAE. ETS : ETS défini ; l'IC porte sur la différence au premier, vérifiée
        par `Decision` (le premier n'en a pas).
        """
        if self.p_meilleur is None:
            return False
        return self.mae_ci_low is not None or self.ets is not None


_CHAMPS_MAE = ("mae", "mae_ci_low", "mae_ci_high")
_CHAMPS_ETS = ("ets", "d_ets", "d_ets_ci_low", "d_ets_ci_high", "p_bh")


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
    # Score qui départage les candidats (#257) : `mae`, ou `ets` au seuil `seuil` (mm).
    score: Score = field(default="mae", kw_only=True)
    seuil: float | None = field(default=None, kw_only=True)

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
        self._verifier_score()
        self._verifier_statut()
        self._verifier_challenger()

    def _verifier_score(self) -> None:
        if self.score not in s.SCORES_SELECTION:
            raise ValueError(f"score inconnu : {self.score!r}")
        if (self.score == "ets") != (self.seuil is not None):
            raise ValueError("un seuil accompagne le score ets, et lui seul")
        if self.seuil is not None and not (math.isfinite(self.seuil) and self.seuil > 0):
            raise ValueError("le seuil doit être fini et strictement positif")
        # Un candidat ne porte que les champs de son score.
        etrangers = _CHAMPS_ETS if self.score == "mae" else _CHAMPS_MAE
        for c in self.candidats:
            if any(getattr(c, nom) is not None for nom in etrangers):
                raise ValueError(
                    f"candidat {c.provider_model_id} : champs étrangers au score {self.score}"
                )

    def _verifier_statut(self) -> None:
        if (self.status == "selected") != (self.provider_model_id is not None):
            raise ValueError("une source est retenue si et seulement si le statut est selected")
        if (self.provider_model_id is None) != (self.p_meilleur is None):
            raise ValueError("P(meilleur) accompagne la source retenue, et elle seule")
        if self.status == "insufficient_data":
            return
        if not all(c.comparable for c in self.candidats):
            raise ValueError(f"{self.status} : chaque candidat doit avoir son IC et P(meilleur)")
        if self.score == "ets":
            # Le premier n'a pas de ΔETS ; chaque autre a sa différence, son IC et sa p BH.
            sans_ic = [c for c in self.candidats if c.d_ets_ci_low is None or c.p_bh is None]
            if len(sans_ic) != 1:
                raise ValueError(
                    f"{self.status} : un seul candidat (le premier) sans IC du ΔETS ni p BH"
                )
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
