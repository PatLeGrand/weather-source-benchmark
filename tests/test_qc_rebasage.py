"""Rebasage de la surveillance SENSOR_DRIFT après un changement légitime (#237)."""

import contextlib
import math
import random
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import Connection, func, insert, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_qc_derive import J0, JOUR, PLANCHERS, SIGMA_MIN, _preparer, heures, serie

from wsb import schema as s
from wsb.alertes import _derives
from wsb.pipeline.appariement import qc_valide
from wsb.pipeline.qc import controler, detecter_derive, enregistrer_rebasage

HEURE = timedelta(hours=1)


def detecter(ecarts: list, rebasages: list[date]) -> list:  # type: ignore[type-arg]
    return detecter_derive(ecarts, PLANCHERS, sigma_min=SIGMA_MIN, rebasages=rebasages)


# --- CUSUM ---------------------------------------------------------------------------------


def test_rebasage_clot_la_derive_et_adopte_le_nouveau_niveau() -> None:
    # Capteur remplacé au jour 60 (+3 °C durable) ; décision humaine au jour 90.
    ecarts = serie(160, saut=[(60, 160, 3.0)])
    (sans,) = detecter(ecarts, [])
    assert (sans.debut, sans.fin) == (J0 + 60 * JOUR, J0 + 160 * JOUR)
    (p,) = detecter(ecarts, [J0 + 90 * JOUR])
    # Épisode clos la veille du rebasage ; ensuite, le nouveau niveau est la référence.
    assert (p.debut, p.fin) == (J0 + 60 * JOUR, J0 + 90 * JOUR)


def test_nouvelle_derive_apres_rebasage_detectee() -> None:
    ecarts = serie(170, saut=[(60, 170, 3.0), (140, 170, 3.0)])
    periodes = detecter(ecarts, [J0 + 90 * JOUR])
    assert [p.debut for p in periodes] == [J0 + 60 * JOUR, J0 + 140 * JOUR]
    # Référence prise après le rebasage : le nouveau niveau (0,4 + 3 °C).
    assert periodes[1].reference == pytest.approx(3.4, abs=0.2)


def test_reference_attend_vingt_jours_apres_rebasage() -> None:
    # Dérive au jour 100, 15 jours seulement après un rebasage au jour 85 : invisible jusqu'à
    # 20 jours valides depuis le rebasage (jour 105), puis détectée.
    periodes = detecter(serie(140, saut=[(100, 140, 3.0)]), [J0 + 85 * JOUR])
    assert [p.debut for p in periodes] == [J0 + 105 * JOUR]


def test_rebasage_sans_derive_ni_dates_en_double() -> None:
    ecarts = serie(200, bruit=0.5)
    assert detecter(ecarts, [J0 + 50 * JOUR, J0 + 50 * JOUR, J0 + 120 * JOUR]) == []
    # Un rebasage antérieur à la série ne change rien d'autre que la borne de la référence.
    a = detecter(serie(90, saut=[(60, 90, 3.0)]), [J0 - 10 * JOUR])
    assert a == detecter(serie(90, saut=[(60, 90, 3.0)]), [])


# --- En base -------------------------------------------------------------------------------


def _inserer(
    conn: Connection,
    ids: dict[str, int],
    jours: range,
    debut_derive: int,
    seconde: int | None = None,
) -> dict[datetime, int]:
    """Observations + 3 voisines ; +3 °C dès `debut_derive`, encore +3 °C dès `seconde`."""
    rng = random.Random(237)
    obs_ids: dict[datetime, int] = {}
    voisines = []
    for d in jours:
        for h in heures(J0 + d * JOUR):
            base = 5.0 + 6.0 * math.sin(2 * math.pi * (h.hour - 9) / 24)
            derive = 3.0 if d >= debut_derive else 0.0
            if seconde is not None and d >= seconde:
                derive += 3.0
            obs_ids[h] = conn.execute(
                insert(s.observations)
                .values(
                    station_id=ids["station"],
                    variable_id=ids["temperature"],
                    valid_time=h,
                    value=base + 0.4 + derive + rng.gauss(0.0, 0.3),
                    payload_id=ids["payload"],
                )
                .returning(s.observations.c.id)
            ).scalar_one()
            for k in ("v0", "v1", "v2"):
                voisines.append(
                    {
                        "external_station_id": ids[k],
                        "variable_id": ids["temperature"],
                        "valid_time": h,
                        "value": base + rng.gauss(0.0, 0.3),
                        "qc_flags": [],
                        "payload_id": ids["payload"],
                    }
                )
    conn.execute(insert(s.observations_external), voisines)
    return obs_ids


def _valide(conn: Connection, obs_id: int) -> bool:
    return bool(conn.execute(select(qc_valide()).where(s.observations.c.id == obs_id)).scalar_one())


def _nb_derives(conn: Connection) -> int:
    return conn.execute(
        select(func.count()).select_from(s.qc_events).where(s.qc_events.c.flag == "SENSOR_DRIFT")
    ).scalar_one()


@pytest.mark.db
def test_en_base_rebasage_neutralise_sans_rien_effacer(conn: Connection, config_dir: Path) -> None:
    ids = _preparer(conn, config_dir)
    obs = _inserer(conn, ids, range(70), debut_derive=50)
    controler(conn)
    flags = _nb_derives(conn)
    assert flags > 0
    jour55, jour62 = obs[heures(J0 + 55 * JOUR)[12]], obs[heures(J0 + 62 * JOUR)[12]]
    assert not _valide(conn, jour55) and not _valide(conn, jour62)
    fin = datetime.combine(J0 + 67 * JOUR, datetime.min.time(), UTC)
    assert _derives(conn, fin + 2 * HEURE)

    # Capteur remplacé le jour 50, constaté et décidé le jour 60 (rebasage au jour 60).
    message = enregistrer_rebasage(
        conn, "sta-test", "temperature_2m", J0 + 60 * JOUR, " capteur remplacé ", fin
    )
    assert "relancée" in message
    (motif,) = conn.execute(select(s.rebasages_derive.c.motif)).scalars()
    assert motif == "capteur remplacé"

    # Flags conservés ; les heures d'avant le rebasage restent exclues, plus celles d'après.
    assert _nb_derives(conn) == flags
    assert not _valide(conn, jour55)
    assert _valide(conn, jour62)
    # Borne 00:00 UTC exacte du jour de reprise.
    assert not _valide(conn, obs[heures(J0 + 59 * JOUR)[23]])
    assert _valide(conn, obs[heures(J0 + 60 * JOUR)[0]])
    # L'alerte de l'épisode se ferme.
    assert _derives(conn, fin + 2 * HEURE) == {}

    # Rejouer le contrôle : rien d'ajouté (référence en attente de 20 jours après le rebasage).
    assert controler(conn).evenements == 0
    assert _nb_derives(conn) == flags


@pytest.mark.db
def test_en_base_rebasage_au_jour_du_remplacement_puis_nouvel_episode(
    conn: Connection, config_dir: Path
) -> None:
    ids = _preparer(conn, config_dir)
    # Capteur remplacé le jour 50 (+3 °C), puis vraie dérive le jour 80 (+3 °C de plus).
    obs = _inserer(conn, ids, range(100), debut_derive=50, seconde=80)
    controler(conn)  # un seul épisode : jours 50 à 96, debut_derive = jour 50
    anciens = _nb_derives(conn)
    jour60, jour85 = obs[heures(J0 + 60 * JOUR)[12]], obs[heures(J0 + 85 * JOUR)[12]]
    assert not _valide(conn, jour60)

    # Cas nominal : rebasage au jour même du remplacement (= début de l'épisode).
    fin = datetime.combine(J0 + 97 * JOUR, datetime.min.time(), UTC)
    enregistrer_rebasage(conn, "sta-test", "temperature_2m", J0 + 50 * JOUR, "capteur", fin)
    assert _valide(conn, jour60)

    # Recalcul : nouvel épisode au jour 80 (référence = jours 50-69). Ses heures, déjà flaggées
    # par l'ancien épisode, reçoivent un nouvel événement, qui exclut.
    assert controler(conn).evenements > 0
    debuts = conn.execute(
        select(s.qc_events.c.details["debut_derive"].astext)
        .where(s.qc_events.c.observation_id == jour85)
        .order_by(s.qc_events.c.id)
    ).scalars()
    assert list(debuts) == [(J0 + 50 * JOUR).isoformat(), (J0 + 80 * JOUR).isoformat()]
    assert _nb_derives(conn) > anciens
    assert _valide(conn, jour60)
    assert not _valide(conn, jour85)
    # Seul le nouvel épisode reste alerté ; rejouer n'ajoute rien.
    assert list(_derives(conn, fin + 2 * HEURE)) == [
        f"derive:sta-test:temperature_2m:{J0 + 80 * JOUR}"
    ]
    assert controler(conn).evenements == 0


@pytest.mark.db
def test_en_base_rebasage_refuse_si_invalide(conn: Connection, config_dir: Path) -> None:
    _preparer(conn, config_dir)
    maintenant = datetime(2027, 3, 10, tzinfo=UTC)
    jour = date(2027, 3, 1)

    def tenter(**kw: object) -> None:
        args: dict[str, object] = {
            "station": "sta-test",
            "variable": "temperature_2m",
            "depuis": jour,
            "motif": "capteur remplacé",
            "maintenant": maintenant,
        }
        args.update(kw)
        enregistrer_rebasage(conn, **args)  # type: ignore[arg-type]

    for kw, attendu in (
        ({"station": "sta-x"}, "station inconnue"),
        ({"variable": "wind_speed_10m"}, "non surveillée"),
        ({"motif": "  "}, "motif obligatoire"),
        ({"depuis": date(2027, 3, 11)}, "futur"),
        ({"depuis": date(2026, 10, 20)}, "mise en service"),
        ({"maintenant": datetime(2027, 3, 10, 5, tzinfo=timezone(timedelta(hours=-5)))}, "UTC"),
    ):
        with pytest.raises(ValueError, match=attendu):
            tenter(**kw)
    tenter()
    with pytest.raises(ValueError, match="déjà enregistré"):
        tenter()
    # Ajout seul : la décision ne se modifie ni ne s'efface.
    for sql in ("UPDATE rebasages_derive SET motif = 'x'", "DELETE FROM rebasages_derive"):
        with pytest.raises(DBAPIError), conn.begin_nested():
            conn.execute(text(sql))


@pytest.mark.db
def test_downgrade_0022_refuse_si_journal_non_vide(conn: Connection, config_dir: Path) -> None:
    from alembic import command
    from test_migrations import _config

    _preparer(conn, config_dir)
    enregistrer_rebasage(
        conn,
        "sta-test",
        "temperature_2m",
        J0,
        "capteur remplacé",
        datetime(2027, 3, 10, tzinfo=UTC),
    )
    with pytest.raises(DBAPIError, match="downgrade refusé"), conn.begin_nested():
        command.downgrade(_config(conn), "0021")


# --- CLI -----------------------------------------------------------------------------------


class _Moteur:
    """Moteur factice : la CLI est testée sans base (la logique l'est ci-dessus)."""

    def begin(self) -> "contextlib.nullcontext[None]":
        return contextlib.nullcontext()

    def dispose(self) -> None:
        pass


ARGS = ["derive-rebaser", "--station", "sta-01", "--variable", "temperature_2m"]


@pytest.mark.parametrize(
    ("depuis", "erreur", "attendu", "code"),
    [
        ("2026-12-01", None, "relancée", 0),
        ("01/12/2026", None, "YYYY-MM-DD", 2),
        ("2026-12-01", ValueError("station inconnue : sta-01"), "station inconnue", 2),
        ("2026-12-01", IntegrityError("x", {}, Exception()), "déjà enregistré", 2),
    ],
)
def test_cli_derive_rebaser(
    monkeypatch: pytest.MonkeyPatch, depuis: str, erreur: Exception | None, attendu: str, code: int
) -> None:
    from typer.testing import CliRunner

    from wsb import db
    from wsb.cli import app
    from wsb.pipeline import qc

    recus: list[tuple[object, ...]] = []

    def faux(*args: object) -> str:
        recus.append(args[1:])
        if erreur is not None:
            raise erreur
        return "Surveillance relancée"

    monkeypatch.setattr(db, "create_engine_utc", lambda: _Moteur())
    monkeypatch.setattr(qc, "enregistrer_rebasage", faux)
    res = CliRunner().invoke(app, [*ARGS, "--depuis", depuis, "--motif", "capteur remplacé"])
    assert res.exit_code == code, res.output
    assert attendu in res.output
    if code == 0:
        ((station, variable, jour, motif, maintenant),) = recus
        assert (station, variable, jour, motif) == (
            "sta-01",
            "temperature_2m",
            date(2026, 12, 1),
            "capteur remplacé",
        )
        assert isinstance(maintenant, datetime) and maintenant.utcoffset() == timedelta(0)
