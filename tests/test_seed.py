"""`wsb seed` : idempotence, mises à jour, jamais de suppression."""

from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, select, text

from wsb import schema
from wsb.referentiel import load_referentiel
from wsb.seed import SeedError, seed

pytestmark = pytest.mark.db

# Tables du référentiel (#38) : celles qui portent `active`.
TABLES = [t for t in schema.metadata.sorted_tables if "active" in t.c]


def _etat(conn: Connection) -> dict[str, list[dict[str, Any]]]:
    return {
        t.name: [dict(r) for r in conn.execute(select(t).order_by(t.c.id)).mappings()]
        for t in TABLES
    }


def _sequences(conn: Connection) -> dict[str, int | None]:
    requete = text("SELECT pg_sequence_last_value(pg_get_serial_sequence(:t, 'id')::regclass)")
    return {t.name: conn.execute(requete, {"t": t.name}).scalar() for t in TABLES}


def _remplacer(path: Path, avant: str, apres: str) -> None:
    texte = path.read_text(encoding="utf-8")
    assert avant in texte
    path.write_text(texte.replace(avant, apres, 1), encoding="utf-8")


def test_seed_deux_fois_meme_etat(conn: Connection, config_dir: Path) -> None:
    ref = load_referentiel(config_dir)
    premier = seed(conn, ref)
    # La base peut déjà contenir la config réelle : seuls les éléments de test sont neufs.
    assert (premier["stations"].inserees, premier["sensors"].inserees) == (1, 2)
    actives = {t.name: len(conn.execute(select(t.c.id).where(t.c.active)).all()) for t in TABLES}
    assert actives["variables"] == len(ref.variables)
    assert actives["provider_models"] == len(list(ref.registre.sources()))
    etat, seqs = _etat(conn), _sequences(conn)

    second = seed(conn, load_referentiel(config_dir))
    assert all(b.vide for b in second.values()), second
    assert _etat(conn) == etat
    assert _sequences(conn) == seqs  # aucun identifiant consommé pour rien


def test_valeurs_chargees(conn: Connection, config_dir: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    st = conn.execute(
        select(schema.stations, schema.locations.c.lat, schema.zones.c.code.label("zone"))
        .select_from(schema.stations)
        .join(schema.locations)
        .join(schema.zones)
        .where(schema.stations.c.code == "sta-test")
    ).one()
    assert (st.lat, st.zone, st.wmo_site_class, st.console_timezone) == (
        45.50171,
        "zone-test",
        4,
        "America/Toronto",
    )
    owm = conn.execute(
        select(schema.providers).where(schema.providers.c.code == "openweathermap")
    ).one()
    assert (owm.api_key_env, owm.api_key_param) == ("OWM_API_KEY", "appid")
    pm = conn.execute(
        select(schema.provider_models.c.runs_utc, schema.models.c.code)
        .select_from(schema.provider_models)
        .join(schema.models)
        .where(schema.provider_models.c.code == "gfs_global")
    ).one()
    assert (pm.runs_utc, pm.code) == ([0, 6, 12, 18], "ncep-gfs")
    sans_modele = conn.execute(
        select(schema.provider_models.c.model_id).where(
            schema.provider_models.c.code == "forecast5"
        )
    ).scalar_one()
    assert sans_modele is None


def test_modification_retrait_retour(conn: Connection, config_dir: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    station = config_dir / "stations" / "sta-test.yaml"
    _remplacer(station, "hauteur_m: 1.5, abri: non_ventile", "hauteur_m: 2.0, abri: non_ventile")
    b = seed(conn, load_referentiel(config_dir))
    assert (b["sensors"].inserees, b["sensors"].modifiees) == (0, 1)
    assert all(v.vide for k, v in b.items() if k != "sensors")

    texte = station.read_text(encoding="utf-8")
    station.unlink()
    b = seed(conn, load_referentiel(config_dir))
    assert (b["locations"].desactivees, b["stations"].desactivees) == (1, 1)
    assert b["sensors"].desactivees == 2
    # Désactivées, jamais supprimées.
    assert conn.execute(select(schema.stations.c.active)).scalars().all() == [False]
    assert conn.execute(select(schema.sensors.c.active)).scalars().all() == [False, False]

    station.write_text(texte, encoding="utf-8")
    b = seed(conn, load_referentiel(config_dir))
    assert (b["stations"].inserees, b["stations"].modifiees) == (0, 1)
    assert conn.execute(select(schema.stations.c.active)).scalars().all() == [True]


def test_perimetre_absent_en_null_sql(conn: Connection, config_dir: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    est_null = conn.execute(
        select(schema.zones.c.perimeter.is_(None)).where(schema.zones.c.code == "zone-test")
    ).scalar_one()
    assert est_null


def test_fenetre_immuable(conn: Connection, config_dir: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    _remplacer(config_dir / "variables.yaml", "fenetre: 1h", "fenetre: 2h")
    with pytest.raises(SeedError, match="window_minutes"):
        seed(conn, load_referentiel(config_dir))


def test_unite_immuable(conn: Connection, config_dir: Path) -> None:
    seed(conn, load_referentiel(config_dir))
    # hPa → Pa reste cohérent pour le registre (conversion connue) : seul le seed doit refuser.
    _remplacer(config_dir / "variables.yaml", "unite: hPa", "unite: Pa")
    with pytest.raises(SeedError, match="pressure_msl"):
        seed(conn, load_referentiel(config_dir))
