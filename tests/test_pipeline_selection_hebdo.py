"""Calcul hebdomadaire des sélections (#202) : règle, hystérésis, journal et alerte."""

from contextlib import nullcontext
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Connection, insert, select, text
from test_pipeline_fiabilite import D0, FIN, ajouter_source_arretee, jeu  # noqa: F401 (fixture)

from wsb import schema as s
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import selection, selection_hebdo, selection_pluie
from wsb.pipeline.fiabilite import calculer_fiabilite
from wsb.pipeline.selection_hebdo import (
    ALGORITHME,
    Cellule,
    convertir,
    executer,
    formater_decisions,
    journal_noms,
)
from wsb.pipeline.selections import Candidat, Decision, dernieres_decisions, journaliser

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
    assert d.algorithm_version == ALGORITHME == "selection-3+hysteresis-1"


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
def test_source_arretee_exclue_et_signalee(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    c = ajouter_source_arretee(conn)
    _plancher(conn, jeu["temperature"], 0.5)
    for fenetre in s.FENETRES_FIABILITE:
        calculer_fiabilite(lambda: nullcontext(conn), fenetre, FIN, replicats=200)
    executer(conn, FIN, LUNDI, None, replicats=200)
    decisions = {
        (d.variable_id, d.lead_bin, d.fenetre): d
        for d in dernieres_decisions(conn, algorithm_version=ALGORITHME)
    }
    for fenetre in s.FENETRES_FIABILITE:
        t = decisions[(jeu["temperature"], "0-6", fenetre)]
        # C, parfaite mais arrêtée, ne bloque ni ne gagne : A reste départagée de B.
        assert (t.status, t.provider_model_id) == ("selected", jeu["a"])
        assert {x.provider_model_id for x in t.candidats} == {jeu["a"], jeu["b"]}
        assert c not in {x.provider_model_id for x in t.candidats}
        assert "sources arrêtées exclues : " in t.motif
        assert "(dernière paire 2026-11-03)" in t.motif


@pytest.mark.db
def test_job_journalise_les_deux_fenetres(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    _plancher(conn, jeu["temperature"], 0.5)
    for fenetre in s.FENETRES_FIABILITE:
        calculer_fiabilite(lambda: nullcontext(conn), fenetre, FIN, replicats=200)
    discord = Discord()

    bilan = executer(conn, FIN, LUNDI, discord, replicats=200)

    # 6 décisions au MAE et 2 pour la pluie (#257) : ETS nul pour A et B, donc ex æquo.
    assert bilan == (
        "8 décisions (selected 2, tied 2, insufficient_data 4) ; 0 changements de source"
    )
    pluie = dernieres_decisions(conn, algorithm_version=selection_pluie.ALGORITHME)
    assert [(d.variable_id, d.lead_bin, d.fenetre, d.status, d.score, d.seuil) for d in pluie] == [
        (jeu["precipitation"], "0-6", f, "tied", "ets", 0.2) for f in ("90j", "cumul")
    ]
    for d in pluie:
        assert [(c.provider_model_id, c.ets, c.n) for c in d.candidats] == [
            (jeu["a"], 0.0, 480),
            (jeu["b"], 0.0, 480),
        ]
        assert all(c.mae is None for c in d.candidats)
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
        assert peu.status == "insufficient_data" and f"moins de {bs.N_MIN} paires" in peu.motif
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
    bilan = executer(conn, FIN, LUNDI, None, replicats=200)
    assert bilan.endswith("fenêtres sans P(meilleur) : cumul")  # cumul non calculé : signalé
    decisions = dernieres_decisions(conn, algorithm_version=ALGORITHME)
    assert {d.status for d in decisions} == {"insufficient_data"}
    assert all(d.motif.endswith("plancher station absent") for d in decisions)
    # La pluie n'a pas de plancher (score catégoriel) : elle est décidée quand même, sur la
    # seule fenêtre dont la période est connue.
    pluie = dernieres_decisions(conn, algorithm_version=selection_pluie.ALGORITHME)
    assert [(d.fenetre, d.status) for d in pluie] == [("90j", "tied")]


@pytest.mark.db
def test_sans_p_meilleur_le_job_echoue(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    """Job quotidien absent : échec visible dans job_runs, rien de journalisé."""
    with pytest.raises(RuntimeError, match=r"aucune P\(meilleur\)"):
        executer(conn, FIN, LUNDI, None, replicats=200)
    assert dernieres_decisions(conn) == []


@pytest.mark.db
def test_job_avant_le_quotidien_utilise_la_veille(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    """Timers rattrapés au redémarrage : le job hebdo passe avant le quotidien du jour."""
    _plancher(conn, jeu["temperature"], 0.5)
    for fenetre in s.FENETRES_FIABILITE:
        calculer_fiabilite(lambda: nullcontext(conn), fenetre, FIN, replicats=200)
    bilan = executer(conn, FIN + timedelta(days=1), LUNDI + timedelta(days=1), None, replicats=200)
    assert f"période du {FIN.isoformat()}" in bilan
    assert {d.period_end for d in dernieres_decisions(conn)} == {FIN}
    # Au-delà de RETARD_MAX, la P(meilleur) est trop ancienne : échec visible.
    with pytest.raises(RuntimeError, match=r"aucune P\(meilleur\)"):
        executer(conn, FIN + timedelta(days=4), LUNDI + timedelta(days=4), None, replicats=200)


@pytest.mark.db
def test_source_en_place_maintenue_puis_bascule(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    """B en place la semaine précédente ; la règle retient A : B maintenue, A challenger, pas
    d'alerte. La semaine suivante, A encore retenue : bascule et alerte B → A."""
    _plancher(conn, jeu["temperature"], 0.5)
    fin0 = FIN - SEMAINE
    journaliser(
        conn,
        Decision(
            variable_id=jeu["temperature"],
            lead_bin="0-6",
            fenetre="90j",
            period_start=fin0 - timedelta(days=90),
            period_end=fin0,
            status="selected",
            provider_model_id=jeu["b"],
            p_meilleur=0.6,
            candidats=(
                Candidat(jeu["a"], 480, 1.5, 1.4, 1.6, 0.4),
                Candidat(jeu["b"], 480, 1.0, 0.9, 1.1, 0.6),
            ),
            motif="semaine précédente",
            algorithm_version=ALGORITHME,
            decide_le=LUNDI - SEMAINE,
            valide_jusqu_au=LUNDI - SEMAINE + timedelta(days=8),
        ),
    )
    calculer_fiabilite(lambda: nullcontext(conn), "90j", FIN, replicats=200)
    discord = Discord()
    executer(conn, FIN, LUNDI, discord, replicats=200)
    (d,) = dernieres_decisions(
        conn, variable_id=jeu["temperature"], lead_bin="0-6", fenetre="90j", au=LUNDI
    )
    assert (d.provider_model_id, d.challenger_id) == (jeu["b"], jeu["a"])
    assert d.motif.startswith("hystérésis")
    assert discord.messages == []  # source retenue inchangée : aucune alerte

    calculer_fiabilite(lambda: nullcontext(conn), "90j", FIN + SEMAINE, replicats=200)
    executer(conn, FIN + SEMAINE, LUNDI + SEMAINE, discord, replicats=200)
    (d,) = dernieres_decisions(conn, variable_id=jeu["temperature"], lead_bin="0-6", fenetre="90j")
    assert (d.provider_model_id, d.challenger_id) == (jeu["a"], None)
    sources = journal_noms(conn)
    assert discord.messages == [
        f"🔁 Sélection temperature_2m 0-6 h (90j) : {sources[jeu['b']]} → {sources[jeu['a']]}"
    ]


@pytest.mark.db
def test_pluie_changement_signale_sans_hysteresis(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    """B retenue pour la pluie la semaine précédente ; cette semaine A et B sont ex æquo (ETS
    nul) : pas d'hystérésis, la décision change tout de suite et l'alerte part."""
    fin0 = FIN - SEMAINE

    def ets(pm: int, d: float | None, p: float) -> Candidat:
        ic = (d - 0.05, d + 0.05) if d is not None else (None, None)
        return Candidat(
            pm, 480, None, None, None, p, ets=0.4 if d is None else 0.1, d_ets=d,
            d_ets_ci_low=ic[0], d_ets_ci_high=ic[1], p_bh=0.01 if d is not None else None,
        )  # fmt: skip

    journaliser(
        conn,
        Decision(
            variable_id=jeu["precipitation"],
            lead_bin="0-6",
            fenetre="90j",
            period_start=fin0 - timedelta(days=90),
            period_end=fin0,
            status="selected",
            provider_model_id=jeu["b"],
            p_meilleur=0.95,
            candidats=(ets(jeu["a"], 0.3, 0.05), ets(jeu["b"], None, 0.95)),
            motif="semaine précédente",
            algorithm_version=selection_pluie.ALGORITHME,
            decide_le=LUNDI - SEMAINE,
            valide_jusqu_au=LUNDI - SEMAINE + timedelta(days=8),
            score="ets",
            seuil=0.2,
        ),
    )
    _plancher(conn, jeu["temperature"], 0.5)
    calculer_fiabilite(lambda: nullcontext(conn), "90j", FIN, replicats=200)
    discord = Discord()
    executer(conn, FIN, LUNDI, discord, replicats=200)
    sources = journal_noms(conn)
    assert discord.messages == [
        f"🔁 Sélection precipitation_1h 0-6 h (90j, ETS) : {sources[jeu['b']]} → tied"
    ]
    (d,) = dernieres_decisions(
        conn, variable_id=jeu["precipitation"], algorithm_version=selection_pluie.ALGORITHME
    )
    assert (d.status, d.period_end, d.challenger_id) == ("tied", FIN, None)


@pytest.mark.db
def test_pluie_en_echec_n_empeche_pas_le_mae(
    conn: Connection,
    jeu: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Erreur SQL côté pluie : décisions au MAE journalisées, échec signalé (#257)."""

    def en_panne(conn: Connection, *args: Any, **kwargs: Any) -> list[Decision]:
        conn.execute(text("SELECT 1 / 0"))  # annule la transaction sans point de sauvegarde
        return []

    monkeypatch.setattr(selection_hebdo, "decisions_pluie", en_panne)
    _plancher(conn, jeu["temperature"], 0.5)
    calculer_fiabilite(lambda: nullcontext(conn), "90j", FIN, replicats=200)
    discord = Discord()
    bilan = executer(conn, FIN, LUNDI, discord, replicats=200)
    assert bilan.startswith("3 décisions (selected 1, tied 0, insufficient_data 2)")
    assert "pluie en échec : DataError" in bilan
    assert len(discord.messages) == 1
    assert discord.messages[0].startswith("⚠️ Sélection de la pluie en échec : DataError")
    assert _nombre_decisions(conn) == 3
    assert _nombre_decisions(conn, selection_pluie.ALGORITHME) == 0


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


def _nombre_decisions(conn: Connection, algorithme: str = ALGORITHME) -> int:
    t = s.selections
    return len(conn.execute(select(t.c.id).where(t.c.algorithm_version == algorithme)).all())


@pytest.mark.db
def test_changement_de_source_signale(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    discord = Discord()
    bilan = _deux_semaines(conn, jeu, discord)
    assert "1 changements de source ; fenêtres sans P(meilleur) : cumul" in bilan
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
    assert _nombre_decisions(conn, selection_pluie.ALGORITHME) == 1  # pluie de la semaine 1


@pytest.mark.db
def test_webhook_absent_journalise_quand_meme(conn: Connection, jeu: dict[str, Any]) -> None:  # noqa: F811
    bilan = _deux_semaines(conn, jeu, None)
    assert "1 changements de source ; alerte non envoyée (webhook absent)" in bilan
    assert _nombre_decisions(conn) == 6
    assert _nombre_decisions(conn, selection_pluie.ALGORITHME) == 2  # une par semaine
