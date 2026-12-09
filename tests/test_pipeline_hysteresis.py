"""Hystérésis des sélections (#201)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, select, text
from sqlalchemy.exc import IntegrityError

from wsb import schema as s
from wsb.pipeline.hysteresis import appliquer, appliquer_et_journaliser
from wsb.pipeline.selections import Candidat, Decision, dernieres_decisions, journaliser
from wsb.referentiel import load_referentiel
from wsb.seed import seed

DEBUT = datetime(2026, 9, 1, tzinfo=UTC)
J = timedelta(days=1)
A, B, C = 1, 2, 3


def _candidat(pm: int, p: float) -> Candidat:
    return Candidat(pm, 400, 1.0 + pm / 10, 0.9 + pm / 10, 1.1 + pm / 10, p)


def _brute(semaine: int, statut: str = "selected", retenue: int | None = A, **ch: Any) -> Decision:
    """Décision de la règle pour la semaine `semaine` (fenêtre 90 jours glissants)."""
    fin = DEBUT + 7 * semaine * J
    p = {A: 0.2, B: 0.2, C: 0.2}
    if retenue is not None:
        p[retenue] = 0.6
    d = Decision(
        variable_id=1,
        lead_bin="24-48",
        fenetre="90j",
        period_start=fin - 90 * J,
        period_end=fin,
        status=statut,  # type: ignore[arg-type]
        provider_model_id=retenue,
        p_meilleur=p[retenue] if retenue is not None else None,
        candidats=tuple(_candidat(pm, p[pm]) for pm in (A, B, C)),
        motif="règle",
        algorithm_version="selection-1+hysteresis-1",
        decide_le=fin + timedelta(hours=2),
        valide_jusqu_au=fin + timedelta(hours=2) + 8 * J,  # comme le job (VALIDITE = 8 j)
    )
    return replace(d, **ch) if ch else d


def _derouler(brutes: list[Decision]) -> list[Decision]:
    journal: list[Decision] = []
    for b in brutes:
        journal.append(appliquer(b, journal[-1] if journal else None))
    return journal


def test_premiere_decision_inchangee() -> None:
    assert appliquer(_brute(1), None) == _brute(1)


def test_alternance_ab_ne_bascule_jamais() -> None:
    journal = _derouler([_brute(i, retenue=A if i % 2 else B) for i in range(1, 9)])
    assert [d.provider_model_id for d in journal] == [A] * 8
    assert [d.challenger_id for d in journal] == [None, B] * 4
    maintenue = journal[1]
    assert maintenue.p_meilleur == 0.2  # P(meilleur) de la source maintenue, pas du challenger
    assert maintenue.motif.startswith("hystérésis : 1 maintenue ; la règle retient 2")


def test_challenger_deux_fois_de_suite_bascule() -> None:
    journal = _derouler(
        [_brute(1), _brute(2, retenue=B), _brute(3, retenue=B), _brute(4, retenue=B)]
    )
    assert [d.provider_model_id for d in journal] == [A, A, B, B]
    assert [d.challenger_id for d in journal] == [None, B, None, None]
    assert journal[2].motif.startswith("bascule de 1 vers 2")
    assert journal[2].p_meilleur == 0.6


def test_challenger_different_repart_de_zero() -> None:
    journal = _derouler(
        [_brute(1), _brute(2, retenue=B), _brute(3, retenue=C), _brute(4, retenue=C)]
    )
    assert [d.provider_model_id for d in journal] == [A, A, A, C]
    assert [d.challenger_id for d in journal] == [None, B, C, None]


@pytest.mark.parametrize("statut", ["tied", "insufficient_data"])
def test_sans_selection_la_regle_passe_telle_quelle(statut: str) -> None:
    brute = _brute(2, statut, None)
    assert appliquer(brute, _brute(1)) == brute
    # La source en place est perdue : la sélection suivante s'applique directement.
    assert appliquer(_brute(3, retenue=B), brute).provider_model_id == B


def test_ex_aequo_entre_deux_remet_a_zero() -> None:
    """A, B (A maintenue), tied, B : après l'ex æquo il n'y a plus de source en place."""
    journal = _derouler(
        [_brute(1), _brute(2, retenue=B), _brute(3, "tied", None), _brute(4, retenue=B)]
    )
    assert [d.provider_model_id for d in journal] == [A, A, None, B]
    assert [d.challenger_id for d in journal] == [None, B, None, None]


def test_source_en_place_non_comparable_bascule_immediate() -> None:
    brute = _brute(2, retenue=B, candidats=(_candidat(B, 0.6), _candidat(C, 0.4)))
    d = appliquer(brute, _brute(1))
    assert (d.provider_model_id, d.challenger_id) == (B, None)
    assert d.motif.startswith("source précédente 1 absente")


def test_decision_precedente_expiree_ignoree() -> None:
    # Semaine 1 : A en place, B challenger. Le job s'arrête 5 semaines (décision expirée au bout
    # de 7 jours). Semaine 7 : B retenue par la règle → pas une seconde période consécutive,
    # mais sans source en place valide la décision brute s'applique telle quelle.
    maintenue = appliquer(_brute(2, retenue=B), _brute(1))
    assert (maintenue.provider_model_id, maintenue.challenger_id) == (A, B)
    reprise = appliquer(_brute(7, retenue=C), maintenue)
    assert (reprise.provider_model_id, reprise.challenger_id) == (C, None)
    assert reprise.motif.startswith("décision précédente expirée")
    # Encore valide (semaine suivante) : l'hystérésis s'applique.
    assert appliquer(_brute(3, retenue=C), maintenue).provider_model_id == A


def test_fenetres_independantes() -> None:
    with pytest.raises(ValueError, match="autre cellule"):
        appliquer(_brute(2, retenue=B, fenetre="cumul"), _brute(1))


@pytest.mark.parametrize(
    ("brute", "precedente", "message"),
    [
        (_brute(1), _brute(1), "période antérieure"),
        # Même période rejouée plus tard : refusée, sinon elle compterait comme une 2e période.
        (_brute(2, retenue=B, decide_le=_brute(2).decide_le + J), _brute(2), "période antérieure"),
        (_brute(2, retenue=B, provider_model_id=B), _brute(1), None),
        (_brute(2, challenger_id=B), _brute(1), "ne porte pas"),
    ],
)
def test_entrees_invalides(brute: Decision, precedente: Decision, message: str | None) -> None:
    if message is None:
        appliquer(brute, precedente)
        return
    with pytest.raises(ValueError, match=message):
        appliquer(brute, precedente)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"challenger_id": A}, "différer"),
        ({"challenger_id": 9}, "parmi les candidats"),
        (
            {"challenger_id": B, "status": "tied", "provider_model_id": None, "p_meilleur": None},
            "selected",
        ),
    ],
)
def test_challenger_invalide(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        _brute(1, **changes)


# --- Base ---------------------------------------------------------------------------------


@pytest.fixture
def pm(conn: Connection, config_dir: Path) -> dict[str, int]:
    seed(conn, load_referentiel(config_dir))
    variable = conn.execute(
        select(s.variables.c.id).where(s.variables.c.code == "temperature_2m")
    ).scalar_one()
    a, b, c = conn.execute(select(s.provider_models.c.id).order_by(s.provider_models.c.id).limit(3))
    return {"variable": variable, "a": a.id, "b": b.id, "c": c.id}


def _en_base(pm: dict[str, int], semaine: int, retenue: str, fenetre: str = "90j") -> Decision:
    ids = {A: pm["a"], B: pm["b"], C: pm["c"]}
    d = _brute(semaine, retenue={"a": A, "b": B}[retenue], fenetre=fenetre)
    return replace(
        d,
        variable_id=pm["variable"],
        provider_model_id=ids[d.provider_model_id] if d.provider_model_id else None,
        candidats=tuple(
            replace(c, provider_model_id=ids[c.provider_model_id]) for c in d.candidats
        ),
    )


@pytest.mark.db
def test_journal_bascule_apres_deux_semaines(conn: Connection, pm: dict[str, int]) -> None:
    for semaine, retenue in [(1, "a"), (2, "b"), (3, "b")]:
        appliquer_et_journaliser(conn, _en_base(pm, semaine, retenue))
    # La fenêtre cumul a sa propre histoire : B y est retenue d'emblée.
    appliquer_et_journaliser(conn, _en_base(pm, 3, "b", "cumul"))

    lignes = conn.execute(
        select(
            s.selections.c.fenetre, s.selections.c.provider_model_id, s.selections.c.challenger_id
        ).order_by(s.selections.c.id)
    ).all()
    assert [tuple(li) for li in lignes] == [
        ("90j", pm["a"], None),
        ("90j", pm["a"], pm["b"]),
        ("90j", pm["b"], None),
        ("cumul", pm["b"], None),
    ]
    courantes = {d.fenetre: d for d in dernieres_decisions(conn, variable_id=pm["variable"])}
    assert courantes["90j"].provider_model_id == pm["b"]
    maintenue = dernieres_decisions(conn, fenetre="90j", au=DEBUT + 15 * J)[0]
    assert maintenue.challenger_id == pm["b"]


@pytest.mark.db
def test_contrainte_challenger(conn: Connection, pm: dict[str, int]) -> None:
    appliquer_et_journaliser(conn, _en_base(pm, 1, "a"))
    with pytest.raises(IntegrityError, match="ck_selections_challenger"), conn.begin_nested():
        conn.execute(
            text(
                "INSERT INTO selections (variable_id, lead_bin, fenetre, period_start, period_end,"
                " status, candidats, motif, algorithm_version, decide_le, valide_jusqu_au,"
                " challenger_id) SELECT variable_id, lead_bin, fenetre, period_start, period_end,"
                " 'insufficient_data', candidats, motif, algorithm_version, decide_le,"
                " valide_jusqu_au, :c FROM selections LIMIT 1"
            ),
            {"c": pm["b"]},
        )


@pytest.mark.db
def test_une_seule_decision_par_periode(conn: Connection, pm: dict[str, int]) -> None:
    # Deux exécutions concurrentes du job : la seconde insertion pour la même période échoue.
    premiere = _en_base(pm, 1, "a")
    journaliser(conn, premiere)
    rejeu = replace(premiere, decide_le=premiere.decide_le + timedelta(minutes=1))
    with pytest.raises(IntegrityError, match="ux_selections_periode"), conn.begin_nested():
        journaliser(conn, rejeu)
    # Autre version d'algorithme : historique séparé, insertion acceptée.
    journaliser(conn, replace(rejeu, algorithm_version="selection-2+hysteresis-1"))
