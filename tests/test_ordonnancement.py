import configparser
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from sqlalchemy import Connection, create_engine, delete, func, insert, select
from typer.testing import CliRunner

from wsb.cli import app
from wsb.db import create_engine_utc
from wsb.ordonnancement import JOBS, executer, jour_utc, lancer, sources_dues
from wsb.providers.base import FetchError, SecretError
from wsb.registry import load_registry
from wsb.schema import job_runs

SYSTEMD = Path(__file__).parents[1] / "deploy" / "vps" / "systemd"
JOUR = datetime(2026, 11, 11, tzinfo=UTC)


def heures_dues(source_id: str) -> list[int]:
    registre = load_registry()
    return [
        h for h in range(24) if source_id in set(sources_dues(registre, JOUR + timedelta(hours=h)))
    ]


@pytest.mark.parametrize(
    ("source", "heures"),
    [
        # Runs 0/6/12/18 + délai 8 h, cadence 6 h : exemple de docs/ordonnancement.md.
        ("open-meteo/gfs_global", [2, 8, 14, 20]),
        # Runs 0/12 + délai 8 h, cadence 12 h.
        ("open-meteo/gem_global", [8, 20]),
        # Runs 0/12 + délai WMS 7 h, cadence 12 h.
        ("environnement-canada/gdps", [7, 19]),
        # Runs 0/6/12/18 sans délai déclaré : délai par défaut de 5 h.
        ("environnement-canada/rdps", [5, 11, 17, 23]),
        # Pas de run publié, cadence 3 h : phase 0.
        ("openweathermap/forecast5", [0, 3, 6, 9, 12, 15, 18, 21]),
    ],
)
def test_heures_dues_de_reference(source: str, heures: list[int]) -> None:
    assert heures_dues(source) == heures


def test_chaque_source_due_selon_sa_cadence_chaque_jour() -> None:
    registre = load_registry()
    for s in registre.sources():
        for jour in (JOUR, JOUR + timedelta(days=1), JOUR + timedelta(days=200)):
            n = sum(
                s.id in set(sources_dues(registre, jour + timedelta(hours=h))) for h in range(24)
            )
            assert n == 24 // s.modele.cadence_snapshot_h, s.id


def test_sources_dues_independant_du_fuseau_et_de_la_minute() -> None:
    registre = load_registry()
    utc = set(sources_dues(registre, JOUR.replace(hour=8, minute=59)))
    autre = datetime(2026, 11, 11, 3, 10, tzinfo=timezone(timedelta(hours=-5)))  # 08:10 UTC
    assert set(sources_dues(registre, autre)) == utc
    with pytest.raises(ValueError, match="fuseau"):
        list(sources_dues(registre, JOUR.replace(tzinfo=None)))


def test_jour_utc() -> None:
    instant = datetime(2026, 11, 11, 4, 20, tzinfo=UTC)
    debut, fin = jour_utc(instant)
    assert debut == datetime(2026, 11, 10, tzinfo=UTC)
    assert fin == datetime(2026, 11, 10, 23, 59, 59, 999999, tzinfo=UTC)
    assert jour_utc(instant, 3)[0] == datetime(2026, 11, 8, tzinfo=UTC)
    # 2026-11-10 22:00 à UTC-5 = 2026-11-11 03:00 UTC : la veille UTC reste le 10.
    local = datetime(2026, 11, 10, 22, tzinfo=timezone(timedelta(hours=-5)))
    assert jour_utc(local)[0] == debut
    with pytest.raises(ValueError, match="fuseau"):
        jour_utc(instant.replace(tzinfo=None))


def test_collecte_sans_source_due_n_appelle_rien() -> None:
    # 04:00 UTC : aucune source du registre actuel n'est due (voir les heures de référence).
    moteur = create_engine("postgresql+psycopg://")  # jamais connecté
    assert JOBS["collecte"](moteur, JOUR.replace(hour=4)) == "aucune source due"


def _lignes(conn: Connection) -> list[tuple[str, str, str | None, bool]]:
    rows = conn.execute(
        select(
            job_runs.c.job,
            job_runs.c.status,
            job_runs.c.detail,
            job_runs.c.finished_at.is_not(None),
        )
        .where(job_runs.c.job == "essai")
        .order_by(job_runs.c.id)
    )
    return [(r[0], r[1], r[2], r[3]) for r in rows]


@pytest.fixture
def autre(conn: Connection) -> Iterator[Connection]:
    """Seconde session sur la même base, pour le verrou."""
    with conn.engine.connect() as c:
        yield c
        c.rollback()


def _verrou_libre(c: Connection, job: str) -> bool:
    cle = func.hashtext(f"wsb-job:{job}")
    pris = c.execute(select(func.pg_try_advisory_lock(cle))).scalar_one()
    if pris:
        c.execute(select(func.pg_advisory_unlock(cle)))
    return bool(pris)


@pytest.mark.db
def test_succes_journalise_et_verrou_tenu_pendant_le_travail(
    conn: Connection, autre: Connection
) -> None:
    pendant: list[bool] = []

    def travail() -> str:
        pendant.append(_verrou_libre(autre, "essai"))
        pendant.append(_verrou_libre(autre, "autre-job"))
        return "bilan"

    assert executer(conn, "essai", travail) == "succes"
    assert pendant == [False, True]
    assert _lignes(conn) == [("essai", "succes", "bilan", True)]
    assert _verrou_libre(autre, "essai")


@pytest.mark.db
def test_echec_journalise_le_type_seul_et_relance(conn: Connection, autre: Connection) -> None:
    def travail() -> str:
        raise RuntimeError("https://api.example/?key=secret")

    with pytest.raises(RuntimeError):
        executer(conn, "essai", travail)
    assert _lignes(conn) == [("essai", "echec", "RuntimeError", True)]
    assert _verrou_libre(autre, "essai")


@pytest.mark.db
def test_chevauchement_saute_sans_executer(conn: Connection, autre: Connection) -> None:
    cle = func.hashtext("wsb-job:essai")
    assert autre.execute(select(func.pg_try_advisory_lock(cle))).scalar_one()
    try:
        appele: list[bool] = []

        def travail() -> str:
            appele.append(True)
            return ""

        statut = executer(conn, "essai", travail)
    finally:
        autre.execute(select(func.pg_advisory_unlock(cle)))
    assert statut == "saute"
    assert appele == []
    assert _lignes(conn) == [("essai", "saute", "verrou déjà pris", True)]


@pytest.mark.db
def test_ligne_en_cours_orpheline_soldee_au_lancement_suivant(conn: Connection) -> None:
    conn.execute(insert(job_runs).values(job="essai", started_at=func.now(), status="en_cours"))
    assert executer(conn, "essai", lambda: "ok") == "succes"
    assert _lignes(conn) == [
        ("essai", "echec", "processus interrompu", True),
        ("essai", "succes", "ok", True),
    ]


@pytest.mark.db
def test_lancer_persiste_le_statut_en_autocommit(
    pg_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = "essai-lancer"
    monkeypatch.setitem(JOBS, job, lambda _engine, maintenant: maintenant.tzname() or "")
    engine = create_engine_utc(pg_url)
    try:
        assert lancer(job, engine) == "succes"
        # Lu depuis une autre session : les statuts sont committés, pas seulement visibles.
        with engine.connect() as c:
            rows = c.execute(
                select(job_runs.c.status, job_runs.c.detail).where(job_runs.c.job == job)
            ).all()
            assert [tuple(r) for r in rows] == [("succes", "UTC")]
    finally:
        with engine.begin() as c:
            c.execute(delete(job_runs).where(job_runs.c.job == job))
        engine.dispose()


def test_cli_refuse_un_job_inconnu() -> None:
    resultat = CliRunner().invoke(app, ["job", "inconnu"])
    assert resultat.exit_code == 2


def test_timers_systemd_en_utc_et_relies_aux_jobs() -> None:
    timers = sorted(SYSTEMD.glob("*.timer"))
    assert {t.stem for t in timers} == {f"wsb-{j}" for j in JOBS}
    for t in timers:
        p = configparser.ConfigParser(strict=False, interpolation=None)
        p.read(t)
        assert p["Timer"]["OnCalendar"].endswith(" UTC"), t.name
        assert p["Timer"]["Unit"] == f"wsb-job@{t.stem.removeprefix('wsb-')}.service"
    service = (SYSTEMD / "wsb-job@.service").read_text()
    assert "ExecStart=/opt/wsb/app/.venv/bin/wsb job %i" in service
    assert "Environment=TZ=UTC" in service


def test_station_wu_enregistre() -> None:
    assert "station-wu" in JOBS


@pytest.mark.parametrize("statut", [200, 401, 204])
def test_job_station_wu_hors_reseau(statut: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WU_API_KEY", "cle-factice-151")
    monkeypatch.setenv("WU_STATION_ID", "STATION-FACTICE-151")
    moteur = MagicMock()
    lecture = moteur.connect.return_value.__enter__.return_value
    lecture.execute.return_value.scalar_one_or_none.side_effect = ["America/Toronto", None]
    lecture.execute.return_value.scalars.return_value = []
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(statut)))
    with (
        patch("httpx.Client", return_value=client) as construire,
        patch("wsb.station.wu_pws.archiver_wu_pws", return_value=True),
    ):
        if statut == 200:
            assert JOBS["station-wu"](moteur, JOUR) == "1 appels, 1 nouveaux ; HTTP [200: 1]"
        else:
            with pytest.raises(FetchError) as erreur:
                JOBS["station-wu"](moteur, JOUR)
            assert str(erreur.value) == f"station WU : aucun HTTP 200 ; statuts [{statut}: 1]"
        construire.assert_called_once_with(timeout=30.0)


def test_job_station_wu_secret_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("WU_API_KEY", raising=False)
    client = httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("aucun appel HTTP")))
    with (
        patch("httpx.Client", return_value=client),
        pytest.raises(SecretError, match="WU_API_KEY"),
    ):
        JOBS["station-wu"](MagicMock(), JOUR)


@pytest.mark.parametrize(("minute", "rattrapage"), [(2, True), (7, False)])
def test_station_wu_rattrapage_horaire(minute: int, rattrapage: bool) -> None:
    moteur = MagicMock()
    bilan = MagicMock(appels=1, nouveaux=1, statuts={200: 1})
    with patch("wsb.station.wu_pws.collecter", return_value=bilan) as collecter:
        JOBS["station-wu"](moteur, JOUR.replace(minute=minute))
    assert collecter.call_args.args[0] is moteur
    assert collecter.call_args.kwargs == {"rattrapage": rattrapage}
