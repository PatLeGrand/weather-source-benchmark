"""Journal des décisions `selections` (#200) : validation, écriture, lecture, ajout seul."""

from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from wsb import schema as s
from wsb.pipeline.selections import (
    Candidat,
    Decision,
    derniere_decision,
    dernieres_decisions,
    journaliser,
)
from wsb.referentiel import load_referentiel
from wsb.seed import seed

FIN = datetime(2026, 11, 30, tzinfo=UTC)
J = timedelta(days=1)


def _candidat(pm: int, p: float | None = 0.5, ic: bool = True) -> Candidat:
    return Candidat(
        provider_model_id=pm,
        n=400,
        mae=1.1,
        mae_ci_low=1.0 if ic else None,
        mae_ci_high=1.2 if ic else None,
        p_meilleur=p,
    )


def _decision(a: int = 1, b: int = 2, **changes: Any) -> Decision:
    d = Decision(
        variable_id=1,
        lead_bin="24-48",
        fenetre="90j",
        period_start=FIN - 90 * J,
        period_end=FIN,
        status="selected",
        provider_model_id=a,
        p_meilleur=0.91,
        candidats=(_candidat(a, 0.91), _candidat(b, 0.09)),
        motif="IC du ΔMAE séparé, p ajustée < 5 %, écart > plancher",
        algorithm_version="selection-1",
        decide_le=FIN + timedelta(hours=2),
        valide_jusqu_au=FIN + 7 * J,
    )
    return replace(d, **changes) if changes else d


# --- Validation Python (sans base) ------------------------------------------------------


def test_decisions_valides() -> None:
    _decision()
    _decision(status="tied", provider_model_id=None, p_meilleur=None)
    _decision(
        status="insufficient_data",
        provider_model_id=None,
        p_meilleur=None,
        candidats=(Candidat(1, 150, 1.3, None, None, None),),
    )
    _decision(status="insufficient_data", provider_model_id=None, p_meilleur=None, candidats=())


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"lead_bin": "3-6"}, "tranche"),
        ({"fenetre": "jour"}, "fenêtre"),
        ({"status": "gagnant"}, "statut"),
        ({"motif": " "}, "motif"),
        ({"algorithm_version": ""}, "algorithm_version"),
        ({"decide_le": datetime(2026, 12, 1)}, "UTC"),  # noqa: DTZ001 (naïf, refusé)
        ({"decide_le": datetime(2026, 12, 1, tzinfo=timezone(timedelta(hours=-5)))}, "UTC"),
        ({"period_start": FIN}, "période"),
        ({"decide_le": FIN - J}, "antérieure"),
        ({"valide_jusqu_au": FIN + timedelta(hours=2)}, "valide_jusqu_au"),
        ({"provider_model_id": None}, "selected"),
        ({"p_meilleur": None}, "P\\(meilleur\\)"),
        ({"provider_model_id": 3}, "parmi les candidats"),
        ({"p_meilleur": 0.8}, "différente"),
        ({"candidats": (_candidat(1, 0.91), _candidat(1, 0.09))}, "double"),
        ({"candidats": (_candidat(1, 0.91), _candidat(2, None))}, "IC et P"),
        ({"candidats": (_candidat(1, 0.91), _candidat(2, 0.09, ic=False))}, "IC et P"),
        ({"status": "tied", "provider_model_id": None, "p_meilleur": None}, None),
        (
            {
                "status": "tied",
                "provider_model_id": None,
                "p_meilleur": None,
                "candidats": (_candidat(1),),
            },
            "deux candidats",
        ),
        ({"status": "tied"}, "selected"),
        ({"status": "insufficient_data", "provider_model_id": None}, "P\\(meilleur\\)"),
    ],
)
def test_decision_invalide(changes: dict[str, Any], message: str | None) -> None:
    if message is None:  # témoin : la même décision sans l'erreur passe
        _decision(**changes)
        return
    with pytest.raises(ValueError, match=message):
        _decision(**changes)


@pytest.mark.parametrize(
    ("valeurs", "message"),
    [
        ({"n": -1}, "n négatif"),
        ({"mae": float("nan")}, "non fini"),
        ({"mae_ci_high": float("inf")}, "non fini"),
        ({"mae": -0.1}, "MAE négatif"),
        ({"mae_ci_high": None}, "IC incomplet"),
        ({"mae": None}, "IC sans MAE"),
        ({"mae_ci_low": 1.3}, "inversées"),
        ({"p_meilleur": 1.01}, "hors"),
    ],
)
def test_candidat_invalide(valeurs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        replace(_candidat(1), **valeurs)


# --- Base ---------------------------------------------------------------------------------


@pytest.fixture
def ids(conn: Connection, config_dir: Path) -> dict[str, int]:
    seed(conn, load_referentiel(config_dir))
    variable = conn.execute(
        select(s.variables.c.id).where(s.variables.c.code == "temperature_2m")
    ).scalar_one()
    a, b = conn.execute(select(s.provider_models.c.id).order_by(s.provider_models.c.id).limit(2))
    return {"variable": variable, "a": a.id, "b": b.id}


def _en_base(ids: dict[str, int], **changes: Any) -> Decision:
    return _decision(ids["a"], ids["b"], variable_id=ids["variable"], **changes)


@pytest.mark.db
def test_ecriture_puis_lecture(conn: Connection, ids: dict[str, int]) -> None:
    decision = _en_base(ids)
    ident = journaliser(conn, decision)
    lue = derniere_decision(conn, ids["variable"], "24-48", "90j")
    assert lue is not None
    assert lue.id == ident
    champs = [f.name for f in fields(Decision)]
    assert {c: getattr(lue, c) for c in champs} == {c: getattr(decision, c) for c in champs}
    assert lue.decide_le.tzinfo is not None and lue.decide_le.utcoffset() == timedelta(0)
    assert derniere_decision(conn, ids["variable"], "24-48", "30j") is None


@pytest.mark.db
def test_recalcul_ajoute_sans_reecrire(conn: Connection, ids: dict[str, int]) -> None:
    premiere = journaliser(conn, _en_base(ids))
    seconde = journaliser(
        conn,
        _en_base(
            ids,
            status="tied",
            provider_model_id=None,
            p_meilleur=None,
            decide_le=FIN + J,
            algorithm_version="selection-2",
            motif="IC du ΔMAE contient 0",
        ),
    )
    autre_cellule = journaliser(conn, _en_base(ids, lead_bin="0-6"))
    assert conn.execute(select(s.selections.c.id).order_by(s.selections.c.id)).scalars().all() == [
        premiere,
        seconde,
        autre_cellule,
    ]
    courantes = dernieres_decisions(conn, variable_id=ids["variable"])
    assert [(d.lead_bin, d.id, d.status) for d in courantes] == [
        ("0-6", autre_cellule, "selected"),
        ("24-48", seconde, "tied"),
    ]
    # Relire le journal tel qu'il était, ou pour une version donnée de l'algorithme.
    avant = derniere_decision(conn, ids["variable"], "24-48", "90j", au=FIN + timedelta(hours=3))
    assert avant is not None and avant.id == premiere
    v1 = derniere_decision(conn, ids["variable"], "24-48", "90j", algorithm_version="selection-1")
    assert v1 is not None and v1.id == premiere


@pytest.mark.db
def test_lecture_en_utc_quel_que_soit_le_fuseau(conn: Connection, ids: dict[str, int]) -> None:
    journaliser(conn, _en_base(ids))
    conn.execute(text("SET LOCAL TIME ZONE 'Europe/Paris'"))
    lue = derniere_decision(conn, ids["variable"], "24-48", "90j")
    assert lue is not None and lue.decide_le == FIN + timedelta(hours=2)
    assert lue.decide_le.utcoffset() == timedelta(0)


@pytest.mark.db
def test_meme_instant_departage_par_id(conn: Connection, ids: dict[str, int]) -> None:
    journaliser(conn, _en_base(ids))
    # Même période : seule une autre version de l'algorithme peut l'ajouter (ux_selections_periode).
    seconde = journaliser(conn, _en_base(ids, motif="recalcul", algorithm_version="selection-2"))
    lue = derniere_decision(conn, ids["variable"], "24-48", "90j")
    assert lue is not None and lue.id == seconde


@pytest.mark.db
def test_role_applicatif_ecrit_et_lit(conn: Connection, ids: dict[str, int]) -> None:
    conn.execute(text("SET LOCAL ROLE wsb_app"))
    ident = journaliser(conn, _en_base(ids))
    lue = derniere_decision(conn, ids["variable"], "24-48", "90j")
    assert lue is not None and lue.id == ident


@pytest.mark.db
def test_droits_wsb_app(conn: Connection, ids: dict[str, int]) -> None:
    droits = {
        d: conn.execute(
            text("SELECT has_table_privilege('wsb_app', 'selections', :d)"), {"d": d}
        ).scalar()
        for d in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
    }
    assert {d for d, ok in droits.items() if ok} == {"SELECT", "INSERT"}


@pytest.mark.db
@pytest.mark.parametrize("role", [None, "wsb_app"])
@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE selections SET motif = 'réécrit'",
        "DELETE FROM selections",
        "TRUNCATE selections",
    ],
    ids=["UPDATE", "DELETE", "TRUNCATE"],
)
def test_ajout_seul(conn: Connection, ids: dict[str, int], role: str | None, sql: str) -> None:
    journaliser(conn, _en_base(ids))
    if role:
        conn.execute(text(f"SET LOCAL ROLE {role}"))
    message = "permission denied" if role else "ajout seul"
    with pytest.raises(DBAPIError, match=message), conn.begin_nested():
        conn.execute(text(sql))


def _inserer_brut(conn: Connection, ids: dict[str, int], **changes: Any) -> None:
    valeurs: dict[str, Any] = {
        "variable_id": ids["variable"],
        "lead_bin": "24-48",
        "fenetre": "90j",
        "period_start": FIN - 90 * J,
        "period_end": FIN,
        "status": "selected",
        "provider_model_id": ids["a"],
        "p_meilleur": 0.91,
        "candidats": [{"provider_model_id": ids["a"]}, {"provider_model_id": ids["b"]}],
        "motif": "m",
        "algorithm_version": "v",
        "decide_le": FIN,
        "valide_jusqu_au": FIN + J,
    }
    valeurs.update(changes)
    conn.execute(s.selections.insert().values(valeurs))


@pytest.mark.db
@pytest.mark.parametrize(
    ("changes", "contrainte"),
    [
        ({}, None),  # témoin
        ({"fenetre": "jour"}, "ck_selections_fenetre"),
        (
            {"status": "gagnant", "provider_model_id": None, "p_meilleur": None},
            "ck_selections_status",
        ),
        ({"p_meilleur": None}, "ck_selections_retenue"),
        ({"p_meilleur": 1.5}, "ck_selections_retenue"),
        ({"status": "tied"}, "ck_selections_retenue"),
        ({"candidats": [{"provider_model_id": 999}]}, "ck_selections_candidats"),
        ({"candidats": {"provider_model_id": 1}}, "ck_selections_candidats"),
        (
            {
                "status": "tied",
                "provider_model_id": None,
                "p_meilleur": None,
                "candidats": [{"provider_model_id": 1}],
            },
            "ck_selections_candidats",
        ),
        ({"decide_le": FIN - J}, "ck_selections_validite"),
        ({"valide_jusqu_au": FIN}, "ck_selections_validite"),
        ({"period_start": FIN}, "ck_selections_period"),
        ({"motif": ""}, "ck_selections_motif"),
        # Score (#257) : ETS avec son seuil, MAE sans seuil.
        ({"score": "ets", "seuil": 0.2}, None),
        ({"score": "brier"}, "ck_selections_score"),
        ({"score": "ets"}, "ck_selections_seuil"),
        ({"seuil": 0.2}, "ck_selections_seuil"),
        ({"score": "ets", "seuil": 0.0}, "ck_selections_seuil"),
        ({"score": "ets", "seuil": float("inf")}, "ck_selections_seuil"),
    ],
)
def test_contraintes(
    conn: Connection, ids: dict[str, int], changes: dict[str, Any], contrainte: str | None
) -> None:
    if contrainte is None:
        _inserer_brut(conn, ids, **changes)
        # Sans score explicite, la décision est au MAE (défaut de la colonne, #257).
        score = conn.execute(select(s.selections.c.score)).scalar_one()
        assert score == changes.get("score", "mae")
        return
    with pytest.raises(IntegrityError, match=contrainte), conn.begin_nested():
        _inserer_brut(conn, ids, **changes)
