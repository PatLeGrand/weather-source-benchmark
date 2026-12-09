"""Tests du registre des fournisseurs (config/providers.yaml), sans base de données."""

import copy
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from wsb.registry import (
    PROVIDERS_PATH,
    Registre,
    load_canonical_units,
    load_registry,
)

UNITES = {"temperature_2m": "degC", "pressure_msl": "hPa"}
HUIT_VARIABLES = {
    "temperature_2m",
    "relative_humidity_2m",
    "dew_point_2m",
    "pressure_msl",
    "wind_speed_10m",
    "wind_direction_10m",
    "wind_gusts_10m",
    "precipitation_1h",
}


def _variable(**surcharge: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "champ": "hourly.temperature_2m",
        "unite_source": "degC",
        "semantique": "instant",
        "statut": "confirme",
    }
    return {**base, **surcharge}


def registre_minimal() -> dict[str, Any]:
    """Dict de registre minimal valide (un fournisseur, un modèle, une variable)."""
    return {
        "version": 1,
        "fournisseurs": {
            "fourn": {
                "nom": "Fournisseur",
                "url_base": "https://exemple.org/api",
                "cle": {"variable_env": "FOURN_API_KEY", "parametre": "key"},
                "quota": {"par_jour": 1000},
                "licence": {
                    "nom": "CC BY 4.0",
                    "url": "https://exemple.org/licence",
                    "attribution": "Exemple",
                    "stockage": "autorisee",
                    "redistribution": "autorisee",
                },
                "source_heure_run": "aucune",
                "fiche": "docs/providers/fourn.md",
                "variables": {"temperature_2m": _variable()},
                "modeles": {
                    "mod": {
                        "nom": "Modèle",
                        "modele_sous_jacent": "modele-x",
                        "runs_utc": [0, 12],
                        "pas": [{"jusqu_a_h": 24, "pas_h": 1}, {"jusqu_a_h": 48, "pas_h": 3}],
                        "cadence_snapshot_h": 12,
                    }
                },
            }
        },
    }


def _modele(d: dict[str, Any]) -> dict[str, Any]:
    m: dict[str, Any] = d["fournisseurs"]["fourn"]["modeles"]["mod"]
    return m


def _fourn(d: dict[str, Any]) -> dict[str, Any]:
    f: dict[str, Any] = d["fournisseurs"]["fourn"]
    return f


@pytest.fixture(scope="module")
def reel() -> Registre:
    return load_registry()


def test_registre_minimal_valide() -> None:
    reg = Registre.model_validate(registre_minimal()).check_variables(UNITES)
    assert [s.id for s in reg.sources()] == ["fourn/mod"]


def _licence(d: dict[str, Any]) -> dict[str, Any]:
    lic: dict[str, Any] = _fourn(d)["licence"]
    return lic


def test_licence_conditions_utilisation_acceptees() -> None:
    d = registre_minimal()
    _licence(d).update(usage_commercial="interdite", consulte_le=date(2026, 12, 4))
    licence = Registre.model_validate(d).fournisseurs["fourn"].licence
    assert licence.usage_commercial == "interdite"
    assert licence.consulte_le == date(2026, 12, 4)


def test_licence_conditions_utilisation_optionnelles() -> None:
    licence = Registre.model_validate(registre_minimal()).fournisseurs["fourn"].licence
    assert licence.usage_commercial is None
    assert licence.consulte_le is None


def test_licence_usage_commercial_hors_vocabulaire_refuse() -> None:
    d = registre_minimal()
    _licence(d)["usage_commercial"] = "peut-etre"
    with pytest.raises(ValidationError):
        Registre.model_validate(d)


@pytest.mark.parametrize(
    "valeur",
    [
        datetime(2026, 12, 4, 10, 30, tzinfo=UTC),
        datetime(2026, 12, 4, 0, 0, tzinfo=UTC),  # minuit pile : reste un datetime
        "2026-12-04",
        "pas une date",
    ],
)
def test_licence_consulte_le_exige_une_date(valeur: Any) -> None:
    d = registre_minimal()
    _licence(d)["consulte_le"] = valeur
    with pytest.raises(ValidationError):
        Registre.model_validate(d)


def test_registre_reel_conditions_utilisation_renseignees(reel: Registre) -> None:
    incomplets = [
        nom
        for nom, f in reel.fournisseurs.items()
        if f.licence.usage_commercial is None or f.licence.consulte_le is None
    ]
    assert incomplets == []


def test_registre_reel_consulte_le_pas_dans_le_futur(reel: Registre) -> None:
    aujourdhui_utc = datetime.now(UTC).date()
    futurs = [
        (nom, f.licence.consulte_le)
        for nom, f in reel.fournisseurs.items()
        if f.licence.consulte_le is not None and f.licence.consulte_le > aujourdhui_utc
    ]
    assert futurs == []


# --- Fichier réel ---


def test_registre_reel_se_charge(reel: Registre) -> None:
    assert len(list(reel.sources())) == 12


def test_open_meteo_une_entree_par_modele(reel: Registre) -> None:
    ids = [s.id for s in reel.sources() if s.fournisseur_id == "open-meteo"]
    assert len(ids) == 7
    assert len(set(ids)) == 7


def test_source_inconnue(reel: Registre) -> None:
    with pytest.raises(KeyError):
        reel.source("inconnu/inconnu")


def test_heritage_variables_fournisseur(reel: Registre) -> None:
    for s in reel.sources():
        if s.fournisseur_id == "open-meteo":
            assert set(s.variables) == HUIT_VARIABLES


@pytest.mark.parametrize("modele", ["gdps", "rdps", "hrdps"])
def test_variables_propres_au_modele(reel: Registre, modele: str) -> None:
    s = reel.source(f"environnement-canada/{modele}")
    assert s.fournisseur.variables == {}
    assert set(s.variables) == HUIT_VARIABLES
    assert s.variables == s.modele.variables


def test_fusion_des_parametres(reel: Registre) -> None:
    p = reel.source("open-meteo/gfs_global").parametres
    assert p["models"] == "gfs_global"
    assert p["wind_speed_unit"] == "ms"


def test_unites_coherentes_avec_les_parametres(reel: Registre) -> None:
    """unite_source suppose un paramètre de requête : sans lui, double conversion."""
    for s in reel.sources():
        if s.fournisseur_id == "open-meteo":
            for code in ("wind_speed_10m", "wind_gusts_10m"):
                assert s.variables[code].unite_source == "m/s"
            assert s.parametres["wind_speed_unit"] == "ms", s.id
        if s.fournisseur_id == "openweathermap":
            assert s.parametres["units"] == "metric", s.id


def test_cle_en_double_refusee(tmp_path: Path) -> None:
    chemin = tmp_path / "providers.yaml"
    chemin.write_text("version: 1\nversion: 1\nfournisseurs: {}\n", encoding="utf-8")
    with pytest.raises(yaml.constructor.ConstructorError, match="clé en double"):
        load_registry(chemin)


def test_ancre_et_fusion_yaml_acceptees(tmp_path: Path) -> None:
    chemin = tmp_path / "providers.yaml"
    chemin.write_text("a: &base {x: 1}\nb:\n  <<: *base\n  y: 2\n", encoding="utf-8")
    with pytest.raises(ValidationError):  # schéma faux, mais le YAML se lit
        load_registry(chemin)


def test_fusion_yaml_surcharge_explicite_acceptee(tmp_path: Path) -> None:
    from wsb.registry import _read_yaml

    chemin = tmp_path / "f.yaml"
    chemin.write_text(
        "a: &a {x: 1, k: 1}\nc: &c {y: 2}\nb: {<<: *a, k: 5}\nd: {<<: [*a, *c], k: 7}\n",
        encoding="utf-8",
    )
    lu = _read_yaml(chemin)
    assert lu["b"] == {"x": 1, "k": 5}
    assert lu["d"] == {"x": 1, "y": 2, "k": 7}


def test_fusion_yaml_cle_explicite_en_double_refusee(tmp_path: Path) -> None:
    from wsb.registry import _read_yaml

    chemin = tmp_path / "f.yaml"
    chemin.write_text("a: &base {x: 1}\nb: {<<: *base, k: 5, k: 6}\n", encoding="utf-8")
    with pytest.raises(yaml.constructor.ConstructorError, match="clé en double"):
        _read_yaml(chemin)


@pytest.mark.parametrize(("cadence", "accepte"), [(12, False), (24, True)])
def test_cadence_un_seul_run_par_jour(cadence: int, accepte: bool) -> None:
    d = registre_minimal()
    _modele(d)["runs_utc"] = [6]
    _modele(d)["cadence_snapshot_h"] = cadence
    if accepte:
        Registre.model_validate(d)
    else:
        with pytest.raises(ValidationError):
            Registre.model_validate(d)


@pytest.mark.parametrize(
    ("cadence", "accepte"), [(12, True), (24, True), (48, True), (18, False), (36, False)]
)
def test_cadence_compatible_avec_la_journee(cadence: int, accepte: bool) -> None:
    d = registre_minimal()
    _modele(d)["cadence_snapshot_h"] = cadence
    if accepte:
        Registre.model_validate(d)
    else:
        with pytest.raises(ValidationError, match="multiple de 24"):
            Registre.model_validate(d)


def test_modele_remplace_variable_heritee() -> None:
    d = registre_minimal()
    _modele(d)["variables"] = {"temperature_2m": _variable(unite_source="degF")}
    s = Registre.model_validate(d).source("fourn/mod")
    assert s.variables["temperature_2m"].unite_source == "degF"


def test_modele_sous_jacent_partage(reel: Registre) -> None:
    a = reel.source("open-meteo/gem_regional").modele.modele_sous_jacent
    b = reel.source("environnement-canada/rdps").modele.modele_sous_jacent
    assert a == b is not None


@pytest.mark.parametrize(
    ("source_id", "attendu"),
    [
        ("environnement-canada/gdps", 240),
        ("environnement-canada/rdps", 84),
        ("environnement-canada/hrdps", 48),
        ("open-meteo/ecmwf_ifs", 360),
        ("openweathermap/forecast5", 120),
    ],
)
def test_echeance_max(reel: Registre, source_id: str, attendu: int) -> None:
    assert reel.source(source_id).modele.echeance_max_h == attendu


def test_cles_uniquement_noms_de_variables_env(reel: Registre) -> None:
    avec_cle = [f for f in reel.fournisseurs.values() if f.cle is not None]
    assert avec_cle
    for f in avec_cle:
        assert f.cle is not None
        assert f.cle.variable_env == f.cle.variable_env.upper()
        assert f.cle.variable_env.replace("_", "").isalnum()


def test_aucune_valeur_de_cle_dans_le_fichier() -> None:
    texte = PROVIDERS_PATH.read_text(encoding="utf-8")
    assert "OWM_API_KEY=" not in texte
    assert "WEATHERAPI_KEY=" not in texte
    assert "appid=" not in texte
    assert "key=" not in texte


def test_load_canonical_units() -> None:
    assert load_canonical_units() == {
        "temperature_2m": "degC",
        "relative_humidity_2m": "percent",
        "dew_point_2m": "degC",
        "pressure_msl": "hPa",
        "wind_speed_10m": "m/s",
        "wind_direction_10m": "deg",
        "wind_gusts_10m": "m/s",
        "precipitation_1h": "mm",
        "shortwave_radiation": "W/m2",
    }


def test_load_registry_fichier_temporaire(tmp_path: Path) -> None:
    import yaml

    chemin = tmp_path / "providers.yaml"
    chemin.write_text(yaml.safe_dump(registre_minimal()), encoding="utf-8")
    vars_path = tmp_path / "variables.yaml"
    vars_path.write_text(
        yaml.safe_dump({"variables": [{"code": "temperature_2m", "unite": "degC", "autre": 1}]}),
        encoding="utf-8",
    )
    assert len(list(load_registry(chemin, vars_path).sources())) == 1


# --- Cas invalides ---


def _alterer_url_http(d: dict[str, Any]) -> None:
    _fourn(d)["url_base"] = "http://exemple.org/api"


def _alterer_champ_inconnu(d: dict[str, Any]) -> None:
    _fourn(d)["inconnu"] = 1


def _alterer_champ_inconnu_modele(d: dict[str, Any]) -> None:
    _modele(d)["inconnu"] = 1


def _alterer_semantique(d: dict[str, Any]) -> None:
    _fourn(d)["variables"]["temperature_2m"]["semantique"] = "moyenne"


def _alterer_runs_non_tries(d: dict[str, Any]) -> None:
    _modele(d)["runs_utc"] = [12, 0]


def _alterer_runs_doublon(d: dict[str, Any]) -> None:
    _modele(d)["runs_utc"] = [0, 0, 12]


def _alterer_runs_vide(d: dict[str, Any]) -> None:
    _modele(d)["runs_utc"] = []


def _alterer_runs_hors_plage(d: dict[str, Any]) -> None:
    _modele(d)["runs_utc"] = [0, 24]


def _alterer_pas_decroissant(d: dict[str, Any]) -> None:
    _modele(d)["pas"] = [{"jusqu_a_h": 48, "pas_h": 1}, {"jusqu_a_h": 24, "pas_h": 1}]


def _alterer_pas_longueur_non_multiple(d: dict[str, Any]) -> None:
    _modele(d)["pas"] = [{"jusqu_a_h": 24, "pas_h": 1}, {"jusqu_a_h": 49, "pas_h": 3}]


def _alterer_pas_vide(d: dict[str, Any]) -> None:
    _modele(d)["pas"] = []


def _alterer_variable_env_minuscules(d: dict[str, Any]) -> None:
    _fourn(d)["cle"]["variable_env"] = "fourn_api_key"


def _alterer_champ_liste_un_element(d: dict[str, Any]) -> None:
    _fourn(d)["variables"]["temperature_2m"]["champ"] = ["a.b"]


def _alterer_url_avec_requete(d: dict[str, Any]) -> None:
    _fourn(d)["url_base"] = "https://exemple.org/api?token=abc"


def _alterer_parametre_booleen(d: dict[str, Any]) -> None:
    # `aqi: no` non cité dans le YAML donne False, qui ne doit pas devenir 0.
    _fourn(d)["parametres"] = {"aqi": False}


def _alterer_cadence_sous_ecart_runs(d: dict[str, Any]) -> None:
    _modele(d)["cadence_snapshot_h"] = 6  # runs toutes les 12 h


def _alterer_version(d: dict[str, Any]) -> None:
    d["version"] = 2


def _alterer_slug(d: dict[str, Any]) -> None:
    d["fournisseurs"]["Fourn Majuscule"] = d["fournisseurs"].pop("fourn")


@pytest.mark.parametrize(
    "alteration",
    [
        _alterer_url_http,
        _alterer_champ_inconnu,
        _alterer_champ_inconnu_modele,
        _alterer_semantique,
        _alterer_runs_non_tries,
        _alterer_runs_doublon,
        _alterer_runs_vide,
        _alterer_runs_hors_plage,
        _alterer_pas_decroissant,
        _alterer_pas_longueur_non_multiple,
        _alterer_pas_vide,
        _alterer_variable_env_minuscules,
        _alterer_champ_liste_un_element,
        _alterer_version,
        _alterer_slug,
        _alterer_url_avec_requete,
        _alterer_parametre_booleen,
        _alterer_cadence_sous_ecart_runs,
    ],
)
def test_registre_invalide_refuse(alteration: Any) -> None:
    d = registre_minimal()
    alteration(d)
    with pytest.raises(ValidationError):
        Registre.model_validate(d)


def test_champ_liste_deux_elements_accepte() -> None:
    d = registre_minimal()
    _fourn(d)["variables"]["temperature_2m"]["champ"] = ["a.b", "c.d"]
    Registre.model_validate(d)


def test_runs_utc_null_accepte() -> None:
    d = registre_minimal()
    _modele(d)["runs_utc"] = None
    Registre.model_validate(d)


def test_check_variables_variable_inconnue() -> None:
    d = copy.deepcopy(registre_minimal())
    _fourn(d)["variables"]["variable_fantaisiste"] = _variable()
    with pytest.raises(ValueError, match="variable inconnue"):
        Registre.model_validate(d).check_variables(UNITES)


def test_check_variables_unite_non_convertible() -> None:
    d = registre_minimal()
    _fourn(d)["variables"] = {"pressure_msl": _variable(unite_source="degC")}
    with pytest.raises(ValueError, match="pressure_msl"):
        Registre.model_validate(d).check_variables(UNITES)


def test_check_variables_unite_convertible_acceptee() -> None:
    d = registre_minimal()
    _fourn(d)["variables"] = {"pressure_msl": _variable(unite_source="Pa")}
    Registre.model_validate(d).check_variables(UNITES)


def test_check_variables_source_sans_variable() -> None:
    d = registre_minimal()
    _fourn(d)["variables"] = {}
    with pytest.raises(ValueError, match="aucune variable"):
        Registre.model_validate(d).check_variables(UNITES)


@pytest.mark.parametrize(("echeance", "accepte"), [(24, True), (48, True), (49, False)])
def test_check_variables_echeance_max_variable(echeance: int, accepte: bool) -> None:
    d = registre_minimal()
    _fourn(d)["variables"] = {"temperature_2m": _variable(echeance_max_h=echeance)}
    r = Registre.model_validate(d)
    if accepte:
        r.check_variables(UNITES)
    else:
        with pytest.raises(ValueError, match="echeance_max_h"):
            r.check_variables(UNITES)


def test_pluie_ec_douteuse_exclue_ou_bornee(reel: Registre) -> None:
    hrdps = reel.source("environnement-canada/hrdps").variables["precipitation_1h"]
    assert hrdps.semantique == "inconnue"
    gdps = reel.source("environnement-canada/gdps").variables["precipitation_1h"]
    assert (gdps.statut, gdps.echeance_max_h) == ("a_confirmer", 84)


@pytest.mark.parametrize(
    ("contenu", "message"),
    [
        ({"autre": 1}, "mal formé"),
        ({"variables": [{"code": "temperature_2m"}]}, "mal formé"),
        (
            {"variables": [{"code": "t", "unite": "degC"}, {"code": "t", "unite": "K"}]},
            "en double",
        ),
    ],
)
def test_load_canonical_units_invalide(tmp_path: Path, contenu: Any, message: str) -> None:
    chemin = tmp_path / "variables.yaml"
    chemin.write_text(yaml.safe_dump(contenu), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_canonical_units(chemin)


@pytest.mark.parametrize("mapping", [{6: 24}, {0: 49}, {0: 0}, {0: True}, {0: 1.5}, {"0": 24}])
def test_cycle_horizon_requires_declared_cycle_strict_int_and_model_bound(mapping: Any) -> None:
    data = registre_minimal()
    _modele(data)["echeances_par_cycle_h"] = mapping
    with pytest.raises(ValidationError):
        Registre.model_validate(data)


@pytest.mark.parametrize("delay", [0, -1, True, 1.5, "8"])
def test_publication_delay_requires_positive_strict_integer(delay: Any) -> None:
    data = registre_minimal()
    _modele(data)["delai_publication_h"] = delay
    with pytest.raises(ValidationError):
        Registre.model_validate(data)


def test_open_meteo_requires_publication_policy() -> None:
    data = registre_minimal()
    _fourn(data)["url_base"] = "https://single-runs-api.open-meteo.com/v1/forecast"
    with pytest.raises(ValidationError, match="délai de publication"):
        Registre.model_validate(data)


def test_historical_catalogue_is_checked_against_canonical_units() -> None:
    data = registre_minimal()
    _fourn(data)["catalogue_variables"] = {"unknown": _variable()}
    with pytest.raises(ValueError, match="variable inconnue"):
        Registre.model_validate(data).check_variables(UNITES)
    _fourn(data)["catalogue_variables"] = {"pressure_msl": _variable(unite_source="mm")}
    with pytest.raises(ValueError):
        Registre.model_validate(data).check_variables(UNITES)
