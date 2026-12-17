"""Critère de sortie de la phase 2 (#211) : conclusion défendable avec IC sur ≥ 3 mois."""

from dataclasses import fields, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, select

from wsb import schema as s
from wsb.pipeline import bootstrap as bs
from wsb.pipeline import selection_hebdo
from wsb.pipeline import sortie_phase2 as sp2
from wsb.pipeline.selections import Candidat, Decision, DecisionJournalisee, journaliser
from wsb.referentiel import load_referentiel
from wsb.seed import seed

J = timedelta(days=1)
SERVICE = date(2026, 11, 26)
STATIONS = (sp2.Station("sta-01", SERVICE),)
SOURCES = {1: "open-meteo/ecmwf_ifs", 2: "environnement-canada/hrdps"}


def _candidat(pm: int, mae: float, bas: float, haut: float, p: float, n: int = 1500) -> Candidat:
    return Candidat(
        provider_model_id=pm, n=n, mae=mae, mae_ci_low=bas, mae_ci_high=haut, p_meilleur=p
    )


def _decision(fin: datetime, **changes: Any) -> DecisionJournalisee:
    d = DecisionJournalisee(
        variable_id=1,
        lead_bin="0-6",
        fenetre="90j",
        period_start=fin - 90 * J,
        period_end=fin,
        status="selected",
        provider_model_id=1,
        p_meilleur=0.97,
        candidats=(_candidat(1, 0.80, 0.74, 0.86, 0.97), _candidat(2, 1.10, 1.02, 1.19, 0.03)),
        motif="IC du ΔMAE séparé, écart > plancher",
        algorithm_version=selection_hebdo.ALGORITHME,
        decide_le=fin + timedelta(hours=5, minutes=30),
        valide_jusqu_au=fin + 8 * J,
        id=1,
    )
    return replace(d, **changes) if changes else d


def _evaluer(*decisions: DecisionJournalisee, maintenant: datetime) -> sp2.Bilan:
    return sp2.evaluer(decisions, STATIONS, maintenant, SOURCES)


# --- Calcul pur --------------------------------------------------------------------------


def test_conclusion_defendable_apres_90_jours() -> None:
    # Période 90 j finissant le 2027-03-01 : début 2026-12-01, après la mise en service.
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    bilan = _evaluer(_decision(fin), maintenant=fin + J)
    (cellule,) = bilan.cellules
    assert cellule.couverture == 90 * J
    assert cellule.manques == ()
    assert bilan.atteint
    assert bilan.atteint_le == datetime(2027, 2, 24, tzinfo=UTC)  # 2026-11-26 + 90 j


def test_duree_insuffisante_comptee_depuis_la_mise_en_service() -> None:
    # Fin 2026-12-14 00:00 : du 2026-11-26 00:00 au 2026-12-14 00:00, 18 jours ; il en manque 72.
    fin = datetime(2026, 12, 14, tzinfo=UTC)
    bilan = _evaluer(_decision(fin), maintenant=fin + J)
    (cellule,) = bilan.cellules
    assert cellule.couverture == 18 * J
    assert cellule.manques == ("18 jours de données sur 90 (encore 72 jours)",)
    assert not bilan.atteint


def test_jours_restants_arrondis_au_dessus() -> None:
    # 89 j 12 h couverts : il manque une demi-journée, donc encore 1 jour.
    fin = datetime(2027, 2, 23, 12, tzinfo=UTC)
    bilan = _evaluer(_decision(fin), maintenant=fin + J)
    assert bilan.cellules[0].manques == ("89 jours de données sur 90 (encore 1 jour)",)


def test_limite_exacte_de_90_jours() -> None:
    fin = datetime(2027, 2, 24, tzinfo=UTC)
    assert _evaluer(_decision(fin), maintenant=fin + J).atteint
    assert not _evaluer(_decision(fin - timedelta(seconds=1)), maintenant=fin + J).atteint


@pytest.mark.parametrize(
    ("changes", "debut_manque"),
    [
        ({"status": "tied", "provider_model_id": None, "p_meilleur": None}, "IC chevauchants"),
        (
            {
                "status": "insufficient_data",
                "provider_model_id": None,
                "p_meilleur": None,
                "motif": "moins de 200 paires",
            },
            "données insuffisantes : moins de 200 paires",
        ),
        ({"challenger_id": 2}, "source maintenue par hystérésis, battue sur la période par"),
    ],
)
def test_statut_non_concluant(changes: dict[str, Any], debut_manque: str) -> None:
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    bilan = _evaluer(_decision(fin, **changes), maintenant=fin + J)
    (cellule,) = bilan.cellules
    assert len(cellule.manques) == 1
    assert cellule.manques[0].startswith(debut_manque)
    assert not bilan.atteint


def test_decision_expiree_non_comptee() -> None:
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    bilan = _evaluer(_decision(fin), maintenant=fin + 9 * J)
    assert bilan.cellules[0].manques == ("décision expirée le 2027-03-09 00:00 UTC",)
    assert not bilan.atteint


def test_une_seule_cellule_suffit() -> None:
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    egalite = _decision(
        fin, lead_bin="6-24", status="tied", provider_model_id=None, p_meilleur=None
    )
    bilan = _evaluer(egalite, _decision(fin), maintenant=fin + J)
    assert [c.defendable for c in bilan.cellules] == [False, True]
    assert bilan.atteint


def test_sans_mise_en_service() -> None:
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    bilan = sp2.evaluer([_decision(fin)], [sp2.Station("sta-01", None)], fin + J, SOURCES)
    assert bilan.cellules[0].couverture == timedelta(0)
    assert bilan.cellules[0].manques == ("aucune station avec une date de mise en service",)
    assert bilan.atteint_le is None


def test_plusieurs_stations_duree_depuis_la_plus_recente() -> None:
    # sta-a depuis le 2026-10-01, sta-b depuis le 2026-12-01 ; fin 2027-03-01, période 90 j
    # depuis le 2026-12-01 : 90 j depuis sta-b. Un jour plus tôt, sta-b n'a que 89 j.
    stations = [sp2.Station("sta-a", date(2026, 10, 1)), sp2.Station("sta-b", date(2026, 12, 1))]
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    assert sp2.evaluer([_decision(fin)], stations, fin + J, SOURCES).atteint
    bilan = sp2.evaluer([_decision(fin - J)], stations, fin + J, SOURCES)
    assert bilan.cellules[0].manques == ("89 jours de données sur 90 (encore 1 jour)",)
    assert bilan.atteint_le == datetime(2027, 3, 1, tzinfo=UTC)
    # Une station sans date n'entre pas dans le calcul.
    avec_sans_date = [*stations, sp2.Station("sta-c", None)]
    assert sp2.evaluer([_decision(fin)], avec_sans_date, fin + J, SOURCES).atteint


def test_cumul_et_periode_anterieure_a_la_mise_en_service() -> None:
    # Cumul de 200 j commençant avant la mise en service : la durée part du 2026-11-26.
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    cumul = _decision(fin, fenetre="cumul", period_start=fin - 200 * J)
    (cellule,) = _evaluer(cumul, maintenant=fin + J).cellules
    assert cellule.couverture == 95 * J  # 2026-11-26 → 2027-03-01
    assert cellule.defendable


def test_expiration_a_la_seconde() -> None:
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    limite = fin + 8 * J
    assert _evaluer(_decision(fin), maintenant=limite).atteint
    assert not _evaluer(_decision(fin), maintenant=limite + timedelta(seconds=1)).atteint


def test_maintenant_doit_etre_utc() -> None:
    with pytest.raises(ValueError, match="UTC"):
        sp2.evaluer([], STATIONS, datetime(2027, 3, 1), SOURCES)  # noqa: DTZ001 (naïf exprès)


# --- Texte -------------------------------------------------------------------------------

NOMS = sp2.Noms(variables={1: "temperature_2m"}, sources=SOURCES)


def test_formater_atteint_avec_ic() -> None:
    fin = datetime(2027, 3, 1, tzinfo=UTC)
    texte = sp2.formater(_evaluer(_decision(fin), maintenant=fin + J), NOMS)
    assert "[DÉFENDABLE] temperature_2m 0-6 h, fenêtre 90j" in texte
    assert "retenue open-meteo/ecmwf_ifs MAE 0.80 IC95 % [0.74 ; 0.86] P(meilleur) 97 %" in texte
    assert "Critère ATTEINT : 1 conclusion(s)" in texte


def test_formater_non_atteint_dit_ce_qui_manque() -> None:
    fin = datetime(2026, 12, 14, tzinfo=UTC)
    egalite = _decision(fin, status="tied", provider_model_id=None, p_meilleur=None)
    texte = sp2.formater(_evaluer(egalite, maintenant=fin + J), NOMS)
    assert "sta-01 : en service depuis le 2026-11-26 (19 jours)" in texte
    assert "ex æquo : open-meteo/ecmwf_ifs MAE 0.80 IC95 % [0.74 ; 0.86]" in texte
    assert "manque : IC chevauchants" in texte
    assert "manque : 18 jours de données sur 90 (encore 72 jours)" in texte
    assert "Critère NON ATTEINT." in texte
    assert "3 mois de données au plus tôt le 2027-02-24 UTC" in texte
    assert "0 selected, 1 tied, 0 insufficient_data" in texte


def test_formater_sans_decision_ni_ic() -> None:
    fin = datetime(2026, 12, 14, tzinfo=UTC)
    sans = _decision(
        fin,
        status="insufficient_data",
        provider_model_id=None,
        p_meilleur=None,
        candidats=(Candidat(1, bs.N_MIN - 1, 0.9, None, None, None),),
    )
    texte = sp2.formater(_evaluer(sans, maintenant=fin + J), NOMS)
    # Sans IC, aucun MAE n'est cité.
    assert f"données insuffisantes (N max {bs.N_MIN - 1}, minimum {bs.N_MIN})" in texte
    assert "0.90" not in texte
    vide = sp2.formater(_evaluer(maintenant=fin + J), NOMS)
    assert "Aucune décision journalisée" in vide


def test_formater_station_sans_date() -> None:
    fin = datetime(2026, 12, 14, tzinfo=UTC)
    bilan = sp2.evaluer([_decision(fin)], [sp2.Station("sta-01", None)], fin + J, SOURCES)
    texte = sp2.formater(bilan, NOMS)
    assert "sta-01 : pas de date de mise en service, aucune paire exploitable" in texte
    assert "manque : aucune station avec une date de mise en service" in texte
    assert "au plus tôt" not in texte


def test_commande_cli_declaree() -> None:
    from typer.testing import CliRunner

    from wsb.cli import app

    resultat = CliRunner().invoke(app, ["sortie-phase2", "--help"])
    assert resultat.exit_code == 0
    assert "phase 2" in resultat.output


# --- Base --------------------------------------------------------------------------------


@pytest.mark.db
def test_charger_depuis_le_journal(conn: Connection, config_dir: Path) -> None:
    seed(conn, load_referentiel(config_dir))  # sta-test, en service depuis le 2026-10-21
    variable = conn.execute(
        select(s.variables.c.id).where(s.variables.c.code == "temperature_2m")
    ).scalar_one()
    a, b = (r.id for r in conn.execute(select(s.provider_models.c.id).order_by("id").limit(2)))
    fin = datetime(2027, 1, 19, tzinfo=UTC)  # 2026-10-21 + 90 j
    modele = _decision(
        fin,
        variable_id=variable,
        provider_model_id=a,
        candidats=(_candidat(a, 0.80, 0.74, 0.86, 0.97), _candidat(b, 1.10, 1.02, 1.19, 0.03)),
    )
    journaliser(conn, Decision(**{f.name: getattr(modele, f.name) for f in fields(Decision)}))
    # Une décision d'un autre algorithme est ignorée.
    autre = replace(modele, lead_bin="6-24", algorithm_version="selection-1")
    journaliser(conn, Decision(**{f.name: getattr(autre, f.name) for f in fields(Decision)}))

    bilan, noms = sp2.charger(conn, fin + J)
    assert [st.code for st in bilan.stations] == ["sta-test"]
    assert [(c.decision.lead_bin, c.defendable) for c in bilan.cellules] == [("0-6", True)]
    assert noms.variables[variable] == "temperature_2m"
    # Avant la décision (`au`), le journal est vide.
    avant, _ = sp2.charger(conn, fin)
    assert avant.cellules == ()
