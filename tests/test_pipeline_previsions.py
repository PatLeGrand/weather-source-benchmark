"""Normalisation des prévisions, sans réseau ni base de données (#57)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from wsb.pipeline.previsions import ligne_forecast, normaliser
from wsb.providers.base import ForecastPoint
from wsb.registry import Source, load_registry

H = timedelta(hours=1)
T = datetime(2026, 11, 1, 12, tzinfo=UTC)
V = "precipitation_1h"


def source(semantique: str = "instant", unite: str = "mm") -> Source:
    base = load_registry().source("open-meteo/gfs_global")
    variable = base.variables[V].model_copy(
        update={"semantique": semantique, "unite_source": unite}
    )
    return base.model_copy(update={"variables": {V: variable}})


def point(
    t: datetime = T, value: float = 1.0, issued: datetime | None = T - 4 * H
) -> ForecastPoint:
    return ForecastPoint(
        source_id=source().id,
        location_id="montreal",
        variable=V,
        issued_at=issued,
        valid_time=t,
        value=value,
        unite_source="mm",
    )


@pytest.mark.parametrize("issued", [T - 4 * H, None])
def test_instant(issued: datetime | None) -> None:
    bilan = normaliser([point(issued=issued)], source(), {V: "mm"})
    [n] = bilan.previsions
    assert (n.valid_time, n.window_start, n.window_end) == (T, None, None)
    assert n.lead_time_hours == (4 if issued else None)
    assert not bilan.ecartes


def test_decalage_pluie_rend_les_sources_comparables() -> None:
    resultats = []
    for semantique, t in [("somme_heure_precedente", T), ("somme_heure_suivante", T - H)]:
        [n] = normaliser([point(t)], source(semantique), {V: "mm"}).previsions
        assert (n.window_start, n.window_end, n.valid_time, n.value) == (T - H, T, T, 1)
        assert n.lead_time_hours == 4
        resultats.append(n)
    assert resultats[0] == resultats[1]


def test_somme_trois_heures() -> None:
    [n] = normaliser([point()], source("somme_3h_precedentes"), {V: "mm"}).previsions
    assert (n.window_start, n.window_end, n.valid_time) == (T - 3 * H, T, T)


def test_desaccumulation_trie_et_soustrait() -> None:
    points = [point(T + H, 5, T - H), point(T, 2, T - H)]
    bilan = normaliser(points, source("cumul_depuis_debut_du_run"), {V: "mm"})
    assert [n.value for n in bilan.previsions] == [2, 3]
    assert [n.lead_time_hours for n in bilan.previsions] == [1, 2]
    assert [(n.window_start, n.window_end) for n in bilan.previsions] == [(T - H, T), (T, T + H)]
    assert not bilan.ecartes


@pytest.mark.parametrize(
    ("points", "cle"),
    [
        ([point()], "cumul_sans_base"),
        ([point(issued=None)], "cumul_sans_base"),
        ([point(T, 2, T - H), point(T + 2 * H, 4, T - H)], "cumul_pas_non_horaire"),
        ([point(T, 2, T - H), point(T + H, 1, T - H)], "cumul_decroissant"),
    ],
)
def test_cumuls_ecartes(points: list[ForecastPoint], cle: str) -> None:
    bilan = normaliser(points, source("cumul_depuis_debut_du_run"), {V: "mm"})
    assert bilan.ecartes == {cle: 1}
    assert len(bilan.previsions) == len(points) - 1


@pytest.mark.parametrize(
    "bascule", [datetime(2026, 3, 8, 7, tzinfo=UTC), datetime(2027, 3, 14, 7, tzinfo=UTC)]
)
def test_passage_a_l_heure_d_ete_conserve_quatre_heures_utc(bascule: datetime) -> None:
    debut = bascule - 2 * H
    heures = [debut + i * H for i in range(4)]
    # 02:00 locale n'existe pas : 00, 01, 03, 04 h à Toronto.
    assert [h.astimezone(ZoneInfo("America/Toronto")).hour for h in heures] == [0, 1, 3, 4]
    bilan = normaliser([point(t, issued=debut - H) for t in heures], source(), {V: "mm"})
    assert [n.valid_time for n in bilan.previsions] == heures
    assert [n.lead_time_hours for n in bilan.previsions] == [1, 2, 3, 4]


def test_changement_heure_conserve_quatre_heures_utc() -> None:
    debut = datetime(2026, 11, 1, 4, tzinfo=UTC)
    heures = [debut + i * H for i in range(4)]
    assert heures[1].astimezone(ZoneInfo("America/Toronto")).hour == 1
    assert heures[2].astimezone(ZoneInfo("America/Toronto")).hour == 1
    bilan = normaliser([point(t, issued=debut - H) for t in heures], source(), {V: "mm"})
    assert [n.valid_time for n in bilan.previsions] == heures
    assert len({n.valid_time for n in bilan.previsions}) == 4
    assert [n.lead_time_hours for n in bilan.previsions] == [1, 2, 3, 4]
    assert not bilan.ecartes


def test_semantique_inconnue() -> None:
    bilan = normaliser([point()], source("inconnue"), {V: "mm"})
    assert bilan.previsions == []
    assert bilan.ecartes == {"semantique_inconnue": 1}


def test_conversion_unite() -> None:
    p = point(value=36).model_copy(update={"unite_source": "km/h"})
    [n] = normaliser([p], source(unite="km/h"), {V: "m/s"}).previsions
    assert n.value == pytest.approx(10)


@pytest.mark.parametrize(
    ("update", "message"),
    [
        ({"source_id": "autre"}, "point de"),
        ({"variable": "absente"}, "variable non déclarée"),
        ({"unite_source": "m"}, "registre"),
    ],
)
def test_incoherence_adaptateur(update: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        normaliser([point().model_copy(update=update)], source(), {V: "mm"})


# À sémantique fixe par variable, la translation temporelle est injective.
# Deux variables restent distinctes dans la clé de sortie : aucun vrai doublon
# après normalisation ne peut être construit avec une Source ordinaire.
def test_doublon_entree() -> None:
    with pytest.raises(ValueError, match="point en doublon"):
        normaliser([point(), point()], source("somme_heure_suivante"), {V: "mm"})


def test_ligne_forecast() -> None:
    [n] = normaliser([point()], source("somme_heure_precedente"), {V: "mm"}).previsions
    assert ligne_forecast(n, run_id=3, variable_id=4, payload_id=5) == {
        "run_id": 3,
        "variable_id": 4,
        "payload_id": 5,
        "valid_time": T,
        "value": 1.0,
        "window_start": T - H,
        "window_end": T,
        "lead_time_hours": 4,
        "probability": None,
    }


def test_premier_cumul_negatif() -> None:
    bilan = normaliser([point(T, -1, T - H)], source("cumul_depuis_debut_du_run"), {V: "mm"})
    assert bilan.previsions == []
    assert bilan.ecartes == {"cumul_negatif": 1}


def test_cumul_decroissant_invalide_la_base() -> None:
    points = [point(T, 2, T - H), point(T + H, 1, T - H), point(T + 2 * H, 4, T - H)]
    bilan = normaliser(points, source("cumul_depuis_debut_du_run"), {V: "mm"})
    assert [n.value for n in bilan.previsions] == [2]
    assert bilan.ecartes == {"cumul_decroissant": 1, "cumul_sans_base": 1}


def test_cumuls_meme_heure_runs_distincts() -> None:
    points = [point(T, 2, T - H), point(T, 3, T - 2 * H)]
    bilan = normaliser(points, source("cumul_depuis_debut_du_run"), {V: "mm"})
    assert [(n.issued_at, n.value) for n in bilan.previsions] == [(T - H, 2)]
    assert bilan.ecartes == {"cumul_sans_base": 1}


def test_cumuls_meme_heure_meme_run_rejetes_en_entree() -> None:
    # Le garde-fou « cumul en doublon » est précédé par celui des entrées.
    with pytest.raises(ValueError, match="point en doublon"):
        normaliser([point(), point(value=2)], source("cumul_depuis_debut_du_run"), {V: "mm"})


def test_max_heure_precedente() -> None:
    bilan = normaliser([point()], source("max_heure_precedente"), {V: "mm"})
    [n] = bilan.previsions
    assert (n.window_start, n.window_end, n.valid_time) == (T - H, T, T)
    assert n.lead_time_hours == 4
    assert n.value == 1
    assert not bilan.ecartes


def test_unite_canonique_absente() -> None:
    with pytest.raises(ValueError, match="unité canonique non déclarée"):
        normaliser([point()], source(), {})


def test_variable_du_catalogue_acceptee() -> None:
    base = source()
    fournisseur = base.fournisseur.model_copy(
        update={"catalogue_variables": {V: base.variables[V]}}
    )
    modele = base.modele.model_copy(update={"variables": {}})
    catalogue = base.model_copy(
        update={"variables": {}, "modele": modele, "fournisseur": fournisseur}
    )
    assert V not in catalogue.variables
    assert V not in catalogue.modele.variables
    assert V in catalogue.variables_connues
    bilan = normaliser([point()], catalogue, {V: "mm"})
    assert len(bilan.previsions) == 1
    assert bilan.previsions[0].value == 1
    assert not bilan.ecartes
