"""Calcul hebdomadaire des sélections (#202) : règle, hystérésis, journal et alerte."""

from contextlib import nullcontext
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Connection, insert, select
from test_pipeline_fiabilite import D0, FIN, jeu  # noqa: F401 (fixture)

from wsb import schema as s
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import selection
from wsb.pipeline.fiabilite import calculer_fiabilite
from wsb.pipeline.selection_hebdo import (
    ALGORITHME,
    Cellule,
    convertir,
    executer,
    formater_decisions,
    journal_noms,
)
from wsb.pipeline.selections import dernieres_decisions

LUNDI = FIN + timedelta(hours=5, minutes=30)  # lundi 05:30 UTC suivant la fin de période
SEMAINE = timedelta(days=7)


# --- Conversion (sans base) -------------------------------------------------------------


def _cellule(probas: dict[int, float | None]) -> Cellule:
    return Cellule(1, "0-6", "90j", D0, FIN, probas)


def _regle_selected() -> tuple[selection.Decision, list[selection.Candidat]]:
    candidats = [
        selection.Candidat("p/a", 400, 1.0, bs.Intervalle(0.9, 1.1)),
        selection.Candidat("p/b", 400, 2.0, bs.Intervalle(1.9, 2.1)),
    ]
    return selection.decider(candidats, {}, 0.5), candidats


def test_conversion_selected() -> None:
    regle, candidats = _regle_selected()
    d = convertir(regle, candidats, _cellule({1: 0.97, 2: 0.03}), {"p/a": 1, "p/b": 2}, LUNDI)
    assert (d.status, d.provider_model_id, d.p_meilleur) == ("selected", 1, 0.97)
    assert [(c.provider_model_id, c.mae_ci_low, c.p_meilleur) for c in d.candidats] == [
        (1, 0.9, 0.97),
        (2, 1.9, 0.03),
    ]
    assert (d.period_start, d.period_end, d.decide_le) == (D0, FIN, LUNDI)
    assert d.valide_jusqu_au == LUNDI + timedelta(days=8)
    assert d.algorithm_version == ALGORITHME == "selection-1+hysteresis-1"


def test_sans_p_meilleur_pas_de_classement() -> None:
    regle, candidats = _regle_selected()
    d = convertir(regle, candidats, _cellule({1: 0.97}), {"p/a": 1, "p/b": 2}, LUNDI)
    assert (d.status, d.provider_model_id, d.p_meilleur) == ("insufficient_data", None, None)
    assert d.motif.startswith("P(meilleur) indisponible : p/b")


# --- Base ---------------------------------------------------------------------------------


def _plancher(conn: Connection, variable: int, valeur: float) -> None:
    conn.execute(
        insert(s.uncertainty_floors).values(
            station_id=conn.execute(select(s.stations.c.id)).scalar_one(),
            variable_id=variable,
            valid_from=D0 - timedelta(days=30),
            floor=valeur,
            sensor_component=valeur,
            sensor_source="defaut",
            representativeness=0.0,
            justification="test",
        )
    )


class Discord:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def __call__(self, lignes: list[str]) -> None:
        self.messages.extend(lignes)


@pytest.mark.db
def test_job_journalise_les_deux_fenetres(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    _plancher(conn, jeu["temperature"], 0.5)
    for fenetre in s.FENETRES_FIABILITE:
        calculer_fiabilite(lambda: nullcontext(conn), fenetre, FIN, replicats=200)
    discord = Discord()

    bilan = executer(conn, FIN, LUNDI, discord, replicats=200)

    assert bilan == (
        "6 décisions (selected 2, tied 0, insufficient_data 4) ; 0 changements de source"
    )
    assert discord.messages == []  # première décision : rien ne change
    decisions = {
        (d.variable_id, d.lead_bin, d.fenetre): d
        for d in dernieres_decisions(conn, algorithm_version=ALGORITHME)
    }
    for fenetre in ("90j", "cumul"):
        t = decisions[(jeu["temperature"], "0-6", fenetre)]
        assert (t.status, t.provider_model_id, t.p_meilleur) == ("selected", jeu["a"], 1.0)
        assert [(c.provider_model_id, c.mae, c.n) for c in t.candidats] == [
            (jeu["a"], 1.0, 480),
            (jeu["b"], 2.0, 480),
        ]
        peu = decisions[(jeu["temperature"], "6-24", fenetre)]
        assert peu.status == "insufficient_data" and "moins de 200 paires" in peu.motif
        vent = decisions[(jeu["vent"], "0-6", fenetre)]
        assert vent.status == "insufficient_data" and "moins de deux sources" in vent.motif

    # Relancé la même semaine : rien de nouveau, l'hystérésis n'avance pas.
    assert executer(conn, FIN, LUNDI + timedelta(hours=1), discord, replicats=200).startswith(
        "aucune décision nouvelle"
    )

    texte = formater_decisions(
        dernieres_decisions(conn, variable_id=jeu["temperature"], algorithm_version=ALGORITHME),
        "temperature_2m",
        journal_noms(conn),
        LUNDI,
    )
    assert "0-6 h, fenêtre 90j : retenue" in texte
    assert "MAE = 1.00  IC95 % [1.00 ; 1.00]  P(meilleur) = 100 %  N = 480" in texte
    assert "6-24 h, fenêtre cumul : données insuffisantes" in texte
    assert "plancher station 0.5" in texte  # valeur du plancher toujours visible
    assert "EXPIRÉE" not in texte


@pytest.mark.db
def test_plancher_absent_aucune_selection(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    calculer_fiabilite(lambda: nullcontext(conn), "90j", FIN, replicats=200)
    executer(conn, FIN, LUNDI, None, replicats=200)
    decisions = dernieres_decisions(conn)
    assert {d.status for d in decisions} == {"insufficient_data"}
    assert all(d.motif.endswith("plancher station absent") for d in decisions)


@pytest.mark.db
def test_sans_p_meilleur_le_job_echoue(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    """Job quotidien absent : échec visible dans job_runs, rien de journalisé."""
    with pytest.raises(RuntimeError, match=r"aucune P\(meilleur\)"):
        executer(conn, FIN, LUNDI, None, replicats=200)
    assert dernieres_decisions(conn) == []


def _deux_semaines(conn: Connection, jeu: dict[str, Any], envoi: Any) -> str:  # noqa: F811
    """Semaine 1 : A retenue (plancher 0,5). Semaine 2 : plancher relevé à 1,5 > écart 1,0."""
    _plancher(conn, jeu["temperature"], 0.5)
    calculer_fiabilite(lambda: nullcontext(conn), "90j", FIN, replicats=200)
    executer(conn, FIN, LUNDI, None, replicats=200)
    conn.execute(
        insert(s.uncertainty_floors).values(
            station_id=conn.execute(select(s.stations.c.id)).scalar_one(),
            variable_id=jeu["temperature"],
            valid_from=D0 - timedelta(days=1),
            floor=1.5,
            sensor_component=1.5,
            sensor_source="defaut",
            representativeness=0.0,
            justification="test : plancher relevé",
        )
    )
    fin2 = FIN + SEMAINE
    calculer_fiabilite(lambda: nullcontext(conn), "90j", fin2, replicats=200)
    return executer(conn, fin2, LUNDI + SEMAINE, envoi, replicats=200)


def _nombre_decisions(conn: Connection) -> int:
    return len(conn.execute(select(s.selections.c.id)).all())


@pytest.mark.db
def test_changement_de_source_signale(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    discord = Discord()
    bilan = _deux_semaines(conn, jeu, discord)
    assert bilan.endswith("1 changements de source")
    sources = journal_noms(conn)
    assert discord.messages == [
        f"🔁 Sélection temperature_2m 0-6 h (90j) : {sources[jeu['a']]} → tied"
    ]
    assert _nombre_decisions(conn) == 6


@pytest.mark.db
def test_envoi_en_echec_rien_journalise(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    def en_panne(lignes: list[str]) -> None:
        raise RuntimeError("Discord a répondu 500")

    with pytest.raises(RuntimeError, match="500"):
        _deux_semaines(conn, jeu, en_panne)
    assert _nombre_decisions(conn) == 3  # semaine 1 seulement : la semaine 2 sera rejouée


@pytest.mark.db
def test_webhook_absent_journalise_quand_meme(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    bilan = _deux_semaines(conn, jeu, None)
    assert bilan.endswith("1 changements de source ; alerte non envoyée (webhook absent)")
    assert _nombre_decisions(conn) == 6
