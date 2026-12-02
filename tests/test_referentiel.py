"""Chargement du référentiel depuis config/ (sans base)."""

from pathlib import Path

import pytest

from wsb.referentiel import load_referentiel


def test_config_reelle() -> None:
    ref = load_referentiel()
    assert len(ref.variables) == 8
    fenetres = {v.code: v.fenetre_min for v in ref.variables}
    assert fenetres["wind_speed_10m"] == 10
    assert fenetres["precipitation_1h"] == 60
    assert fenetres["temperature_2m"] is None


def test_planchers_config_reelle() -> None:
    planchers = load_referentiel().planchers
    assert planchers["temperature_2m"].capteur == 1.5  # constructeur, de -20 à 10 °C
    assert planchers["temperature_2m"].representativite == 0.5
    assert planchers["pressure_msl"].capteur == 5.0
    assert "precipitation_1h" not in planchers  # jugée par scores catégoriels


def test_planchers_variable_inconnue(config_dir: Path) -> None:
    (config_dir / "planchers.yaml").write_text(
        "version: 1\nplanchers:\n  neige: {capteur: 1, representativite: 1, justification: x}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="variables inconnues"):
        load_referentiel(config_dir)


def test_planchers_negatif_refuse(config_dir: Path) -> None:
    (config_dir / "planchers.yaml").write_text(
        "version: 1\nplanchers:\n"
        "  temperature_2m: {capteur: -1, representativite: 1, justification: x}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="mal formé"):
        load_referentiel(config_dir)


def test_config_de_test(config_dir: Path) -> None:
    ref = load_referentiel(config_dir)
    assert list(ref.zones) == ["zone-test"]
    (st,) = ref.stations
    assert st.id == "sta-test"
    assert st.capteurs["temperature_2m"].precision == 1.0


def test_sans_zones_ni_stations(config_dir: Path) -> None:
    (config_dir / "zones.yaml").unlink()
    for f in (config_dir / "stations").iterdir():
        f.unlink()
    ref = load_referentiel(config_dir)
    assert ref.zones == {}
    assert ref.stations == []


def _station(config_dir: Path) -> Path:
    return config_dir / "stations" / "sta-test.yaml"


@pytest.mark.parametrize(
    ("avant", "apres", "message"),
    [
        ("zone: zone-test", "zone: inconnue", "zone inconnue"),
        ("temperature_2m: {", "temperature_3m: {", "variables inconnues"),
        ("America/Toronto", "Mars/Olympus", "fuseau IANA inconnu"),
        ("classe_omm: 4", "classe_omm: 6", "classe_omm"),
        ("precision: 1.0", "precision: -1.0", "precision"),
        ("lat: 45.50171", "lat: 91", "lat"),
        ("serveur_ntp: pool.ntp.org", "serveur_ntp: x\ninconnu: 1", "inconnu"),
    ],
)
def test_station_invalide(config_dir: Path, avant: str, apres: str, message: str) -> None:
    p = _station(config_dir)
    texte = p.read_text(encoding="utf-8")
    assert avant in texte
    p.write_text(texte.replace(avant, apres), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_referentiel(config_dir)


def test_id_different_du_fichier(config_dir: Path) -> None:
    _station(config_dir).rename(config_dir / "stations" / "sta-autre.yaml")
    with pytest.raises(ValueError, match="nom de fichier"):
        load_referentiel(config_dir)


def test_fenetre_obligatoire(config_dir: Path) -> None:
    _remplacer_variables(config_dir, "    fenetre: 1h\n", "")
    with pytest.raises(ValueError, match="sans `fenetre`"):
        load_referentiel(config_dir)


def _remplacer_variables(config_dir: Path, avant: str, apres: str) -> None:
    p = config_dir / "variables.yaml"
    texte = p.read_text(encoding="utf-8")
    assert avant in texte
    p.write_text(texte.replace(avant, apres, 1), encoding="utf-8")


def test_cli_config_invalide(config_dir: Path) -> None:
    from typer.testing import CliRunner

    from wsb.cli import app

    (config_dir / "zones.yaml").unlink()  # la station référence une zone absente
    r = CliRunner().invoke(app, ["seed", "--config-dir", str(config_dir)])
    assert r.exit_code == 1
    assert "zone inconnue" in r.output


def test_fenetre_illisible(config_dir: Path) -> None:
    p = config_dir / "variables.yaml"
    p.write_text(
        p.read_text(encoding="utf-8").replace("fenetre: 10min", "fenetre: 10 minutes", 1),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="fenetre illisible"):
        load_referentiel(config_dir)
