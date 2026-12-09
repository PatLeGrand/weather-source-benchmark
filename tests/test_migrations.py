"""Migrations : conformes au schéma déclaré, et réversibles."""

from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, Connection, inspect, text
from sqlalchemy.exc import DBAPIError
from test_pipeline_metriques import T, _inserer_obs, ids_metriques

from wsb import schema
from wsb.referentiel import load_referentiel
from wsb.seed import seed

pytestmark = pytest.mark.db
__all__ = ["ids_metriques"]  # fixture réutilisée

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


def _config(conn: Connection) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["connection"] = conn
    return cfg


def test_base_conforme_au_schema(conn: Connection) -> None:
    command.upgrade(_config(conn), "head")
    diff = compare_metadata(MigrationContext.configure(conn), schema.metadata)
    assert diff == []


def test_contraintes_check_conformes(conn: Connection) -> None:
    # compare_metadata ignore les CHECK : on compare leurs noms.
    command.upgrade(_config(conn), "head")
    en_base = {
        (t, c["name"])
        for t in schema.metadata.tables
        for c in inspect(conn).get_check_constraints(t)
    }
    declarees = {
        (t.name, c.name)
        for t in schema.metadata.tables.values()
        for c in t.constraints
        if isinstance(c, CheckConstraint)
    }
    assert en_base == declarees


def test_downgrade_puis_upgrade(conn: Connection) -> None:
    # Dans la transaction annulée de `conn` : le DDL PostgreSQL est transactionnel.
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    assert set(inspect(conn).get_table_names()) & set(schema.metadata.tables) == set()
    command.upgrade(cfg, "head")
    assert set(schema.metadata.tables) <= set(inspect(conn).get_table_names())


def test_downgrade_refuse_si_archive_non_vide(conn: Connection) -> None:
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    conn.execute(
        text(
            "INSERT INTO raw_payloads (sha256, hash_version, source, fetched_at, url, "
            "http_status, body_bytes, body_sha256, blob_path) VALUES (repeat('b', 64), 1, "
            "'station:x', '2026-11-04T00:00:00Z', '/', 200, 0, repeat('c', 64), 'station/x/b')"
        )
    )
    with pytest.raises(DBAPIError, match="downgrade refusé"), conn.begin_nested():
        command.downgrade(cfg, "0001")


def test_downgrade_0011_refuse_si_journal_non_vide(conn: Connection) -> None:
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    conn.execute(
        text(
            "INSERT INTO raw_payloads (sha256, hash_version, source, fetched_at, url, "
            "http_status, body_bytes, body_sha256, blob_path) VALUES (repeat('d', 64), 1, "
            "'a/b', '2026-11-04T00:00:00Z', '/', 200, 0, repeat('c', 64), 'a/b/d')"
        )
    )
    conn.execute(
        text(
            "INSERT INTO payload_normalisations (payload_id, version_normaliseur, resultat, "
            "nb_runs, nb_previsions, motif) SELECT id, 'v', 'echec', 0, 0, 'x' FROM raw_payloads"
        )
    )
    with pytest.raises(DBAPIError, match="downgrade refusé"), conn.begin_nested():
        command.downgrade(cfg, "0010")


def test_wsb_lecture_ne_lit_que_le_schema_grafana(conn: Connection) -> None:
    # Rôle de test dans la transaction annulée : CREATE ROLE est transactionnel.
    command.upgrade(_config(conn), "head")
    conn.execute(text("CREATE ROLE wsb_test_grafana NOLOGIN IN ROLE wsb_lecture"))
    # Vue ajoutée après la migration : lisible grâce aux privilèges par défaut.
    conn.execute(text("CREATE VIEW grafana.vue_future AS SELECT 1 AS x"))
    conn.execute(text("SET LOCAL ROLE wsb_test_grafana"))
    for vue in ("observations", "previsions", "metriques", "completude", "vue_future"):
        conn.execute(text(f"SELECT * FROM grafana.{vue} LIMIT 1"))
        for droit in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert not conn.execute(
                text("SELECT has_table_privilege(:t, :d)"), {"t": f"grafana.{vue}", "d": droit}
            ).scalar()
    for interdit in (
        "SELECT 1 FROM public.observations LIMIT 1",
        "SELECT 1 FROM public.raw_payloads LIMIT 1",
        "CREATE VIEW grafana.x AS SELECT 1",
    ):
        conn.execute(text("SAVEPOINT s"))
        with pytest.raises(DBAPIError, match="permission denied"):
            conn.execute(text(interdit))
        conn.execute(text("ROLLBACK TO SAVEPOINT s"))


def test_0015_lieu_de_la_station_dans_grafana_observations(
    conn: Connection, ids_metriques: dict[str, Any]
) -> None:
    cfg = _config(conn)
    _inserer_obs(conn, ids_metriques, "temperature_2m", T, 10.0)
    requete = text("SELECT station, lieu FROM grafana.observations")
    # Lieu = code du lieu de la station (une station porte le code de son lieu, #38).
    assert conn.execute(requete).all() == [("sta-test", "sta-test")]

    conn.execute(text("CREATE ROLE wsb_test_lieu NOLOGIN IN ROLE wsb_lecture"))

    def lue_par_wsb_lecture(sql: str) -> list[Any]:
        conn.execute(text("SET LOCAL ROLE wsb_test_lieu"))
        try:
            return list(conn.execute(text(sql)).all())
        finally:
            conn.execute(text("RESET ROLE"))

    # Vue recréée par le downgrade : lisible par `wsb_lecture`, sans `lieu`.
    command.downgrade(cfg, "0014")
    colonnes = {c["name"] for c in inspect(conn).get_columns("observations", "grafana")}
    assert "lieu" not in colonnes
    assert lue_par_wsb_lecture("SELECT station FROM grafana.observations") == [("sta-test",)]
    # Et de nouveau après l'upgrade.
    command.upgrade(cfg, "head")
    assert lue_par_wsb_lecture("SELECT station, lieu FROM grafana.observations") == [
        ("sta-test", "sta-test")
    ]


def test_une_seule_tete_alembic() -> None:
    # Deux migrations parallèles sur la même révision parente : à renuméroter avant fusion.
    assert len(ScriptDirectory.from_config(Config(str(ALEMBIC_INI))).get_heads()) == 1


def test_0018_selections_reversible_et_protegee(conn: Connection) -> None:
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0017")
    assert "selections" not in inspect(conn).get_table_names()
    command.upgrade(cfg, "head")
    # Trigger et droits recréés : la table reste en ajout seul après un aller-retour.
    triggers = conn.execute(
        text(
            "SELECT tgname FROM pg_trigger WHERE tgrelid = 'selections'::regclass"
            " AND NOT tgisinternal"
        )
    ).scalars()
    assert set(triggers) == {"selections_ajout_seul", "selections_sans_truncate"}
    for droit, attendu in (("INSERT", True), ("UPDATE", False), ("DELETE", False)):
        assert (
            conn.execute(
                text("SELECT has_table_privilege('wsb_app', 'selections', :d)"), {"d": droit}
            ).scalar()
            is attendu
        )


def test_downgrade_0018_refuse_si_journal_non_vide(conn: Connection, config_dir: Path) -> None:
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    seed(conn, load_referentiel(config_dir))
    conn.execute(
        text(
            "INSERT INTO selections (variable_id, lead_bin, fenetre, period_start, period_end, "
            "status, candidats, motif, algorithm_version, decide_le, valide_jusqu_au) "
            "SELECT id, '0-6', '90j', '2026-09-01Z', '2026-11-30Z', 'insufficient_data', "
            "'[]', 'moins de 200 paires', 'v', '2026-11-30Z', '2026-12-07Z' "
            "FROM variables LIMIT 1"
        )
    )
    with pytest.raises(DBAPIError, match="downgrade refusé"), conn.begin_nested():
        command.downgrade(cfg, "0017")


def test_0021_doublons_existants_conserves(conn: Connection, config_dir: Path) -> None:
    """Doublons d'avant 0021 : rien n'est supprimé, l'unicité vaut pour les nouvelles lignes."""
    cfg = _config(conn)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0020")
    seed(conn, load_referentiel(config_dir))
    decision = (
        "INSERT INTO selections (variable_id, lead_bin, fenetre, period_start, period_end, "
        "status, candidats, motif, algorithm_version, decide_le, valide_jusqu_au) "
        "SELECT id, '0-6', '90j', '2026-09-01Z', '2026-11-30Z', 'insufficient_data', "
        "'[]', 'moins de 200 paires', 'v', '2026-11-30Z', '2026-12-07Z' "
        "FROM variables ORDER BY id LIMIT 1"
    )
    conn.execute(text(decision))
    conn.execute(text(decision))
    command.upgrade(cfg, "head")
    assert conn.execute(text("SELECT count(*) FROM selections")).scalar() == 2
    # Index partiel (id > max) : une nouvelle ligne passe, la suivante identique est refusée.
    conn.execute(text(decision))
    with pytest.raises(DBAPIError, match="ux_selections_periode"), conn.begin_nested():
        conn.execute(text(decision))
