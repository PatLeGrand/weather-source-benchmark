"""Observations des stations voisines ECCC (#169) : parse, conversion, archive, base.

Hors réseau : le transport httpx rend les fixtures réelles de `tests/fixtures/eccc_climat_horaire`
et lève sur toute requête inattendue.
"""

import copy
import hashlib
import json
import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, func, select, text
from sqlalchemy.exc import DBAPIError

from wsb import archive, schema
from wsb.archive import Entree, archiver_voisine
from wsb.providers.base import USER_AGENT, FetchError, PayloadError
from wsb.referentiel import load_referentiel
from wsb.registry import CONFIG_DIR, load_registry
from wsb.seed import seed
from wsb.voisines import (
    FENETRE,
    SOURCE,
    Bilan,
    collecter,
    convertir,
    debut_fenetre,
    empreinte,
    parser,
    recevoir,
    rejouer,
    url_requete,
)

FIXTURES = Path(__file__).parent / "fixtures" / "eccc_climat_horaire"
PLAGES = {
    "temperature_2m": (-50.0, 45.0),
    "dew_point_2m": (-60.0, 35.0),
    "relative_humidity_2m": (1.0, 100.0),
    "wind_speed_10m": (0.0, 75.0),
    "wind_direction_10m": (0.0, 360.0),
    "precipitation_1h": (0.0, 200.0),
}
H = datetime(2026, 12, 4, 4, tzinfo=UTC)  # heure de référence des fixtures 2026-12-02
MAINTENANT = datetime(2026, 12, 4, 12, 30, tzinfo=UTC)
TOUTES = {"7014160": "7014160_2026-12-02", "7018563": "7018563_2026-12-02"}
TOUTES["7027329"] = "7027329_2026-12-02"


def _brut(nom: str) -> bytes:
    return (FIXTURES / f"{nom}.json").read_bytes()


def _doc(nom: str) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(_brut(nom))
    return doc


def _corps(doc: dict[str, Any]) -> bytes:
    return json.dumps(doc).encode()


def _lignes(nom: str, identifiant: str) -> dict[tuple[str, datetime], Any]:
    obs = convertir(parser(_brut(nom), identifiant), PLAGES)
    return {(o.variable, o.valid_time): o for o in obs}


# --- parse et conversion sur les fixtures réelles -------------------------------------------


def test_valeurs_de_reference_7014160() -> None:
    lignes = _lignes("7014160_2026-12-02", "7014160")
    assert lignes[("temperature_2m", H)].value == 8.3
    assert lignes[("dew_point_2m", H)].value == 3.5
    assert lignes[("relative_humidity_2m", H)].value == 72
    assert lignes[("wind_speed_10m", H)].value == pytest.approx(13 / 3.6)  # 3,6111 m/s
    assert lignes[("wind_speed_10m", H)].window_start is None
    assert lignes[("wind_direction_10m", H)].value == 270.0
    pluie = lignes[("precipitation_1h", H)]
    assert pluie.value == 0.0
    assert (pluie.window_start, pluie.window_end) == (H - timedelta(hours=1), H)
    assert all(o.qc_flags == () for o in lignes.values())


@pytest.mark.parametrize(
    ("identifiant", "temp", "vitesse_kmh", "direction"),
    [("7018563", 7.0, 13, 310.0), ("7027329", 9.9, 26, 280.0)],
)
def test_valeurs_de_reference_autres_stations(
    identifiant: str, temp: float, vitesse_kmh: float, direction: float
) -> None:
    lignes = _lignes(TOUTES[identifiant], identifiant)
    assert lignes[("temperature_2m", H)].value == temp
    assert lignes[("wind_speed_10m", H)].value == pytest.approx(vitesse_kmh / 3.6)
    assert lignes[("wind_direction_10m", H)].value == direction


def test_nombre_de_lignes_et_utc_egal_local_plus_5h() -> None:
    attendu = {"7014160": 263, "7018563": 271, "7027329": 283}
    for identifiant, nom in TOUTES.items():
        brut = _brut(nom)
        heures = parser(brut, identifiant)
        assert len(heures) == 48
        assert len(convertir(heures, PLAGES)) == attendu[identifiant]
        for f in json.loads(brut)["features"]:
            p = f["properties"]
            local = datetime.fromisoformat(p["LOCAL_DATE"])  # heure locale, sans fuseau
            utc = datetime.fromisoformat(p["UTC_DATE"])
            assert utc - local == timedelta(hours=5)
        assert all(h.valid_time.tzinfo is UTC for h in heures)


def test_calme_sans_ligne_de_direction() -> None:
    doc = _doc("7014160_2026-12-02")
    calmes = [
        datetime.strptime(f["properties"]["UTC_DATE"], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)
        for f in doc["features"]
        if f["properties"]["WIND_DIRECTION"] == 0
    ]
    assert len(calmes) == 25
    lignes = _lignes("7014160_2026-12-02", "7014160")
    for t in calmes:
        assert ("wind_direction_10m", t) not in lignes
        assert lignes[("wind_speed_10m", t)].value == 0.0  # la vitesse nulle reste une mesure
    assert not [o for (v, _), o in lignes.items() if v == "wind_direction_10m" and o.value == 0]


def test_valeurs_manquantes_flag_m_sans_ligne() -> None:
    doc = _doc("7027329_2025-06-03")
    manquantes = [f for f in doc["features"] if f["properties"]["TEMP"] is None]
    assert len(manquantes) == 3
    assert all(f["properties"]["TEMP_FLAG"] == "M" for f in manquantes)
    lignes = _lignes("7027329_2025-06-03", "7027329")
    assert len(lignes) == 9 * 6
    assert ("temperature_2m", datetime(2025, 6, 3, 18, tzinfo=UTC)) not in lignes
    assert ("precipitation_1h", datetime(2025, 6, 3, 19, tzinfo=UTC)) not in lignes
    assert ("temperature_2m", datetime(2025, 6, 3, 21, tzinfo=UTC)) in lignes


def test_station_sans_direction_m_dans_la_fixture_2026() -> None:
    doc = _doc("7027329_2026-12-02")
    m = [f for f in doc["features"] if f["properties"]["WIND_DIRECTION"] is None]
    assert len(m) == 1 and m[0]["properties"]["WIND_DIRECTION_FLAG"] == "M"


# --- cas limites de conversion (fixture altérée en mémoire) ---------------------------------


def _modifie(**champs: Any) -> list[Any]:
    """Convertit la première heure de 7014160 avec des propriétés remplacées."""
    doc = _doc("7014160_2026-12-02")
    doc["features"] = doc["features"][:1]
    doc["numberMatched"] = doc["numberReturned"] = 1
    doc["features"][0]["properties"].update(champs)
    return convertir(parser(_corps(doc), "7014160"), PLAGES)


def _par_variable(obs: list[Any]) -> dict[str, Any]:
    return {o.variable: o for o in obs}


def test_flag_non_m_sur_valeur_presente() -> None:
    o = _par_variable(_modifie(TEMP=3.0, TEMP_FLAG="E", WIND_SPEED=10, WIND_SPEED_FLAG="B"))
    assert o["temperature_2m"].value == 3.0
    assert o["temperature_2m"].qc_flags == ("ECCC_E",)
    assert o["wind_speed_10m"].qc_flags == ("ECCC_B",)
    assert o["dew_point_2m"].qc_flags == ()


def test_hors_plage_conserve_et_marque() -> None:
    o = _par_variable(_modifie(TEMP=60.0, TEMP_FLAG="E", RELATIVE_HUMIDITY=0, PRECIP_AMOUNT=-1))
    assert o["temperature_2m"].value == 60.0
    assert o["temperature_2m"].qc_flags == ("ECCC_E", "HORS_PLAGE")
    assert o["relative_humidity_2m"].qc_flags == ("HORS_PLAGE",)
    assert o["precipitation_1h"].qc_flags == ("HORS_PLAGE",)


def test_direction_36_devient_nord_et_vitesse_nulle_sans_direction() -> None:
    o = _par_variable(_modifie(WIND_DIRECTION=36, WIND_SPEED=10))
    assert o["wind_direction_10m"].value == 0.0
    o = _par_variable(_modifie(WIND_DIRECTION=27, WIND_SPEED=0))
    assert "wind_direction_10m" not in o
    assert o["wind_speed_10m"].value == 0.0


def test_valeur_nulle_sans_ligne_meme_avec_flag() -> None:
    o = _par_variable(_modifie(TEMP=None, TEMP_FLAG="M", PRECIP_AMOUNT=None))
    assert "temperature_2m" not in o
    assert "precipitation_1h" not in o


# --- PayloadError : aucune extraction partielle ---------------------------------------------


def _altere(modif: Any) -> bytes:
    doc = copy.deepcopy(_doc("7014160_2026-12-02"))
    modif(doc)
    return _corps(doc)


def _prop(i: int, **champs: Any) -> Any:
    return lambda doc: doc["features"][i]["properties"].update(champs)


@pytest.mark.parametrize(
    "modif",
    [
        lambda d: d.update(numberMatched=96),  # réponse paginée
        lambda d: d.update(numberReturned=47),
        lambda d: d["features"].pop(),
        lambda d: d.update(type="Feature"),
        lambda d: d.pop("features"),
        lambda d: d.update(numberMatched=True),
        _prop(3, CLIMATE_IDENTIFIER="7018563"),
        _prop(3, UTC_DATE="2026-12-02T10:30:00"),
        _prop(3, UTC_DATE="2026-12-02 10:00:00"),
        _prop(3, UTC_DATE="2026-12-02T10:00:00Z"),
        _prop(3, UTC_DATE="2026-13-02T10:00:00", UTC_MONTH=13),
        _prop(3, UTC_DATE=None),
        _prop(3, UTC_DAY=9),  # UTC_DATE incohérente avec UTC_YEAR/MONTH/DAY
        _prop(3, TEMP="8.3"),
        _prop(3, TEMP=True),
        _prop(3, TEMP_FLAG=1),
        _prop(3, WIND_DIRECTION=40),
        _prop(3, WIND_DIRECTION=-1),
        lambda d: d["features"][3]["properties"].pop("PRECIP_AMOUNT"),
        lambda d: d["features"][3].pop("properties"),
    ],
)
def test_payload_error_sans_extraction_partielle(modif: Any) -> None:
    with pytest.raises(PayloadError):
        parser(_altere(modif), "7014160")


def test_payload_error_utc_date_en_double() -> None:
    def doubler(doc: dict[str, Any]) -> None:
        doc["features"][3]["properties"] = copy.deepcopy(doc["features"][4]["properties"])

    with pytest.raises(PayloadError, match="double"):
        parser(_altere(doubler), "7014160")


@pytest.mark.parametrize("corps", [b"", b"pas du json", b"[]", b'{"type": "FeatureCollection"}'])
def test_payload_error_corps_invalide(corps: bytes) -> None:
    with pytest.raises(PayloadError):
        parser(corps, "7014160")


def test_parser_refuse_une_autre_station() -> None:
    with pytest.raises(PayloadError, match="CLIMATE_IDENTIFIER"):
        parser(_brut("7014160_2026-12-02"), "7018563")


# --- URL, réseau, archive -------------------------------------------------------------------


def test_url_requete_format_exact() -> None:
    debut = debut_fenetre(datetime(2026, 12, 4, 12, 24, 36, tzinfo=UTC))
    assert debut == datetime(2026, 12, 2, 12, tzinfo=UTC)
    assert url_requete("7014160", debut) == (
        "https://api.weather.gc.ca/collections/climate-hourly/items?f=json"
        "&CLIMATE_IDENTIFIER=7014160&datetime=2026-12-02T04:00:00/.."
        "&sortby=UTC_DATE&limit=500"
    )
    assert FENETRE.total_seconds() == 48 * 3600


@pytest.mark.parametrize("decalage_h", [3.5, 4, 5, 6, 7, 8])
def test_borne_locale_couvre_la_fenetre_utc(decalage_h: float) -> None:
    # Le filtre porte sur LOCAL_DATE = UTC - décalage : la première heure reçue,
    # en UTC, vaut borne + décalage ; elle ne doit jamais dépasser `debut`.
    debut = datetime(2026, 12, 2, 12, tzinfo=UTC)
    borne = re.search(r"datetime=([0-9T:-]+)/", url_requete("7014160", debut))
    assert borne is not None
    premiere_utc = datetime.fromisoformat(borne.group(1)).replace(tzinfo=UTC) + timedelta(
        hours=decalage_h
    )
    assert premiere_utc <= debut


def test_debut_fenetre_exige_un_fuseau_et_convertit_en_utc() -> None:
    with pytest.raises(ValueError, match="fuseau"):
        debut_fenetre(datetime.fromisoformat("2026-12-04T12:00:00"))
    local = datetime(2026, 12, 4, 7, 59, tzinfo=timezone(timedelta(hours=-5)))
    assert debut_fenetre(local) == datetime(2026, 12, 2, 12, tzinfo=UTC)


@pytest.mark.parametrize("identifiant", ["", "70&x=1", "7014160/..", "a b"])
def test_url_requete_refuse_un_identifiant_douteux(identifiant: str) -> None:
    with pytest.raises(ValueError, match="identifiant"):
        url_requete(identifiant, MAINTENANT)


def _transport(
    requetes: list[httpx.Request], *, statut: int = 200, corps: dict[str, bytes] | None = None
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        requetes.append(request)
        identifiant = parse_qs(request.url.query.decode())["CLIMATE_IDENTIFIER"][0]
        if (
            request.url.scheme != "https"
            or request.url.host != "api.weather.gc.ca"
            or request.url.path != "/collections/climate-hourly/items"
            or identifiant not in TOUTES
        ):
            raise AssertionError(f"requête inattendue : {request.url}")
        contenu = (corps or {}).get(identifiant, _brut(TOUTES[identifiant]))
        return httpx.Response(statut, content=contenu)

    return httpx.MockTransport(handler)


def test_recevoir_requete_et_entree() -> None:
    requetes: list[httpx.Request] = []
    instant = datetime(2026, 12, 4, 12, 24, 40, tzinfo=UTC)
    with httpx.Client(transport=_transport(requetes)) as client:
        entree = recevoir(
            client, "eccc-7014160", "7014160", debut_fenetre(MAINTENANT), lambda: instant
        )
    (requete,) = requetes
    assert requete.headers["User-Agent"] == USER_AGENT
    assert str(requete.url) == entree.url
    assert entree.url.endswith("datetime=2026-12-02T04:00:00/..&sortby=UTC_DATE&limit=500")
    corps = _brut("7014160_2026-12-02")
    assert entree.sha256 == empreinte("eccc-7014160", 200, corps)
    assert empreinte("eccc-7027329", 200, corps) != entree.sha256
    assert empreinte("eccc-7014160", 500, corps) != entree.sha256
    assert (entree.source, entree.hash_version, entree.location) == (SOURCE, 1, "eccc-7014160")
    assert (entree.fetched_at, entree.http_status, entree.body) == (instant, 200, corps)


def test_recevoir_ne_suit_pas_les_redirections_et_archive_l_erreur() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://exemple.invalid/"}, content=b"x")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        entree = recevoir(client, "eccc-7014160", "7014160", debut_fenetre(MAINTENANT))
    assert entree.http_status == 302
    assert entree.body == b"x"


def test_recevoir_convertit_les_erreurs_httpx_sans_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("délai dépassé", request=request)

    with (
        httpx.Client(transport=httpx.MockTransport(handler)) as client,
        pytest.raises(FetchError) as e,
    ):
        recevoir(client, "eccc-7014160", "7014160", debut_fenetre(MAINTENANT))
    assert "weather.gc.ca" not in str(e.value)
    assert e.value.__cause__ is None and e.value.__suppress_context__


def _entree(**changements: Any) -> Entree:
    corps = b"{}"
    base: dict[str, Any] = {
        "sha256": hashlib.sha256(corps).hexdigest(),
        "hash_version": 1,
        "source": SOURCE,
        "location": "eccc-7014160",
        "fetched_at": MAINTENANT,
        "url": url_requete("7014160", debut_fenetre(MAINTENANT)),
        "http_status": 200,
        "body": corps,
    }
    return Entree(**{**base, **changements})


@pytest.mark.parametrize(
    "changement",
    [
        {"source": "eccc/normales-1991-2020"},
        {"url": "http://api.weather.gc.ca/collections/climate-hourly/items?f=json"},
        {"url": "https://exemple.invalid/collections/climate-hourly/items?f=json"},
        {"url": "https://api.weather.gc.ca.exemple.invalid/collections/climate-hourly/items"},
        {"url": "https://api.weather.gc.ca/collections/climate-stations/items?f=json"},
        {"url": "https://api.weather.gc.ca/collections/climate-hourly/items?f=json#x"},
    ],
)
def test_archiver_voisine_refuse(changement: dict[str, Any], tmp_path: Path) -> None:
    class _SansBase:
        def execute(self, *_: Any, **__: Any) -> None:
            raise AssertionError("aucune écriture attendue")

    with pytest.raises(ValueError, match="ECCC"):
        archiver_voisine(_SansBase(), _entree(**changement), racine=tmp_path)  # type: ignore[arg-type]
    assert list(tmp_path.iterdir()) == []


# --- configuration --------------------------------------------------------------------------


def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(math.sqrt(a))


def test_config_distances_et_identifiants_coherents() -> None:
    ref = load_referentiel()
    stations = {s.id: s for s in ref.stations}
    assert len(ref.voisines) == 3
    for v in ref.voisines:
        assert v.id == f"{v.reseau}-{v.identifiant}"
        for code, distance in v.voisine_de.items():
            s = stations[code].emplacement
            calculee = _haversine_km(s.lat, s.lon, v.emplacement.lat, v.emplacement.lon)
            assert distance == pytest.approx(calculee, abs=0.5), v.id


def test_referentiel_refuse_voisine_de_station_inconnue(config_dir: Path) -> None:
    (config_dir / "voisines.yaml").write_text(
        "version: 1\nvoisines:\n"
        "  - {id: eccc-1, nom: A, reseau: eccc, identifiant: '1',\n"
        "     emplacement: {lat: 45, lon: -73, altitude_m: 1}, voisine_de: {sta-absente: 10}}\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="stations inconnues"):
        load_referentiel(config_dir)


@pytest.mark.parametrize(
    ("changements", "motif"),
    [
        ({"id": "eccc-1", "identifiant": "2"}, "double"),
        ({"id": "eccc-2", "identifiant": "1"}, "double"),
        ({"identifiant": ""}, "mal formé"),
        ({"reseau": "metar"}, "mal formé"),
        ({"voisine_de": {"sta-test": 0}}, "mal formé"),
    ],
)
def test_referentiel_valide_les_voisines(
    config_dir: Path, changements: dict[str, Any], motif: str
) -> None:
    premiere: dict[str, Any] = {
        "id": "eccc-1",
        "nom": "A",
        "reseau": "eccc",
        "identifiant": "1",
        "emplacement": {"lat": 45, "lon": -73, "altitude_m": 1},
        "voisine_de": {"sta-test": 10},
    }
    seconde = {**premiere, "id": "eccc-2", "identifiant": "2", **changements}
    contenu = {"version": 1, "voisines": [premiere, seconde]}
    (config_dir / "voisines.yaml").write_text(json.dumps(contenu), encoding="utf-8")  # JSON ⊂ YAML
    with pytest.raises(ValueError, match=motif):
        load_referentiel(config_dir)


def test_referentiel_sans_fichier_voisines(config_dir: Path) -> None:
    assert load_referentiel(config_dir).voisines == []


# --- base -----------------------------------------------------------------------------------


class _Moteur:
    """Moteur réduit à une connexion de test : tout reste dans sa transaction annulée."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    @contextmanager
    def connect(self) -> Iterator[Connection]:
        yield self.conn

    begin = connect


def _semer(conn: Connection) -> None:
    seed(conn, load_referentiel())


def _compte(conn: Connection) -> int:
    return conn.execute(select(func.count()).select_from(schema.observations_external)).scalar_one()


@pytest.mark.db
def test_seed_cree_stations_externes_et_voisinages(conn: Connection) -> None:
    ref = load_referentiel()
    bilans = seed(conn, ref)
    assert not bilans["external_stations"].desactivees
    externes = conn.execute(
        select(
            schema.external_stations.c.code,
            schema.external_stations.c.network,
            schema.external_stations.c.network_station_id,
            schema.external_stations.c.elevation_m,
        ).order_by(schema.external_stations.c.code)
    ).all()
    assert [(r.code, r.network, r.network_station_id) for r in externes] == [
        ("eccc-7014160", "eccc", "7014160"),
        ("eccc-7018563", "eccc", "7018563"),
        ("eccc-7027329", "eccc", "7027329"),
    ]
    distances = conn.execute(
        select(schema.external_stations.c.code, schema.station_neighbours.c.distance_km)
        .select_from(schema.station_neighbours)
        .join(
            schema.external_stations,
            schema.external_stations.c.id == schema.station_neighbours.c.external_station_id,
        )
        .join(schema.stations, schema.stations.c.id == schema.station_neighbours.c.station_id)
        .where(schema.stations.c.code == "sta-01")
    ).all()
    assert {r.code: r.distance_km for r in distances} == {
        "eccc-7014160": 31.8,
        "eccc-7018563": 53.1,
        "eccc-7027329": 59.0,
    }
    second = seed(conn, load_referentiel())
    assert second["external_stations"].vide and second["station_neighbours"].vide


@pytest.mark.db
def test_seed_refuse_de_changer_l_identite_reseau(conn: Connection) -> None:
    from wsb.seed import SeedError

    _semer(conn)
    ref = load_referentiel()
    v = ref.voisines[0].model_copy(update={"identifiant": "9999999"})
    ref2 = type(ref)(
        variables=ref.variables,
        registre=ref.registre,
        zones=ref.zones,
        stations=ref.stations,
        planchers=ref.planchers,
        voisines=[v, *ref.voisines[1:]],
    )
    with pytest.raises(SeedError, match="network_station_id"):
        seed(conn, ref2)


@pytest.mark.db
def test_collecter_archive_insere_et_reste_idempotent(conn: Connection, tmp_path: Path) -> None:
    _semer(conn)
    requetes: list[httpx.Request] = []
    with httpx.Client(transport=_transport(requetes)) as client:
        bilan = collecter(_Moteur(conn), client, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
        assert len(requetes) == 3
        assert all("datetime=2026-12-02T04:00:00/.." in str(r.url) for r in requetes)
        assert (bilan.appels, bilan.nouveaux, bilan.inserees) == (3, 3, 263 + 271 + 283)
        assert bilan.statuts == {200: 3}
        assert (bilan.echecs_parse, bilan.echecs_reseau) == (0, 0)
        assert _compte(conn) == 817

        # Valeur de référence de bout en bout : 7014160, 2026-12-04T04:00 UTC.
        t = schema.observations_external
        v = schema.variables
        ligne = conn.execute(
            select(t.c.value, t.c.window_start, t.c.window_end, t.c.qc_flags, t.c.payload_id)
            .join(v, v.c.id == t.c.variable_id)
            .join(schema.external_stations)
            .where(
                schema.external_stations.c.code == "eccc-7014160",
                v.c.code == "precipitation_1h",
                t.c.valid_time == H,
            )
        ).one()
        assert (ligne.value, ligne.window_end, ligne.qc_flags) == (0.0, H, [])
        assert ligne.window_start == H - timedelta(hours=1)
        archive_ligne = conn.execute(
            select(schema.raw_payloads).where(schema.raw_payloads.c.id == ligne.payload_id)
        ).one()
        assert archive_ligne.source == SOURCE and archive_ligne.location == "eccc-7014160"
        assert archive.lire_blob(archive_ligne.blob_path, tmp_path) == _brut("7014160_2026-12-02")

        second = collecter(_Moteur(conn), client, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    assert (second.nouveaux, second.inserees) == (0, 0)
    assert second.appels == 3
    assert _compte(conn) == 817


@pytest.mark.db
def test_collecter_ignore_une_station_inactive(conn: Connection, tmp_path: Path) -> None:
    _semer(conn)
    conn.execute(
        schema.external_stations.update()
        .where(schema.external_stations.c.code == "eccc-7018563")
        .values(active=False)
    )
    requetes: list[httpx.Request] = []
    with httpx.Client(transport=_transport(requetes)) as client:
        bilan = collecter(_Moteur(conn), client, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    assert bilan.appels == 2
    assert all("7018563" not in str(r.url) for r in requetes)


@pytest.mark.db
def test_http_500_archive_sans_parse(conn: Connection, tmp_path: Path) -> None:
    _semer(conn)
    with httpx.Client(
        transport=_transport([], statut=500, corps=dict.fromkeys(TOUTES, b"boom"))
    ) as c:
        bilan = collecter(_Moteur(conn), c, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    assert bilan.statuts == {500: 3}
    assert (bilan.inserees, bilan.echecs_parse) == (0, 0)
    assert bilan.nouveaux == 3  # même corps d'erreur, trois stations : trois payloads
    assert _compte(conn) == 0
    statuts = (
        conn.execute(
            select(schema.raw_payloads.c.http_status).where(schema.raw_payloads.c.source == SOURCE)
        )
        .scalars()
        .all()
    )
    assert set(statuts) == {500}


@pytest.mark.db
def test_payload_invalide_archive_compte_et_n_empeche_pas_les_autres(
    conn: Connection, tmp_path: Path
) -> None:
    _semer(conn)
    paginee = _doc("7018563_2026-12-02")
    paginee["numberMatched"] = 96
    with httpx.Client(transport=_transport([], corps={"7018563": _corps(paginee)})) as c:
        bilan = collecter(_Moteur(conn), c, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    assert (bilan.nouveaux, bilan.echecs_parse, bilan.inserees) == (3, 1, 263 + 283)
    # La réponse invalide est archivée telle quelle, sans aucune ligne extraite.
    corps = conn.execute(
        select(schema.raw_payloads.c.blob_path).where(
            schema.raw_payloads.c.location == "eccc-7018563"
        )
    ).scalar_one()
    assert json.loads(archive.lire_blob(corps, tmp_path))["numberMatched"] == 96


@pytest.mark.db
def test_erreur_reseau_comptee_sans_arreter_les_autres(conn: Connection, tmp_path: Path) -> None:
    _semer(conn)
    fixture = _transport([])

    def handler(request: httpx.Request) -> httpx.Response:
        if "7018563" in str(request.url):
            raise httpx.ConnectError("refusé", request=request)
        return fixture.handle_request(request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        bilan = collecter(_Moteur(conn), c, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    assert (bilan.appels, bilan.echecs_reseau, bilan.inserees) == (3, 1, 263 + 283)


@pytest.mark.db
def test_rejouer_est_idempotent_et_complete_les_lignes_manquantes(
    conn: Connection, tmp_path: Path
) -> None:
    _semer(conn)
    with httpx.Client(transport=_transport([])) as client:
        collecter(_Moteur(conn), client, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    assert rejouer(_Moteur(conn), tmp_path).inserees == 0  # type: ignore[arg-type]
    # Lignes perdues (table vidée dans la transaction de test) : le rejeu les reconstruit
    # depuis l'archive, sans toucher au brut.
    conn.execute(text("ALTER TABLE observations_external DISABLE TRIGGER USER"))
    conn.execute(text("DELETE FROM observations_external"))
    conn.execute(text("ALTER TABLE observations_external ENABLE TRIGGER USER"))
    bilan = rejouer(_Moteur(conn), tmp_path)  # type: ignore[arg-type]
    assert (bilan.inserees, bilan.echecs_parse) == (817, 0)
    assert isinstance(bilan, Bilan)


@pytest.mark.db
def test_premiere_valeur_conservee(conn: Connection, tmp_path: Path) -> None:
    _semer(conn)
    revise = _doc("7014160_2026-12-02")
    revise["features"][-1]["properties"]["TEMP"] = -20.0
    with httpx.Client(transport=_transport([])) as c:
        collecter(_Moteur(conn), c, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    with httpx.Client(transport=_transport([], corps={"7014160": _corps(revise)})) as c:
        bilan = collecter(_Moteur(conn), c, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    assert bilan.inserees == 0
    assert bilan.nouveaux == 1  # le brut révisé est archivé
    valeur = conn.execute(
        select(schema.observations_external.c.value)
        .join(schema.variables)
        .join(schema.external_stations)
        .where(
            schema.external_stations.c.code == "eccc-7014160",
            schema.variables.c.code == "temperature_2m",
            schema.observations_external.c.valid_time == H,
        )
    ).scalar_one()
    assert valeur == 8.3


@pytest.mark.db
def test_ajout_seul_refuse_update_et_delete(conn: Connection, tmp_path: Path) -> None:
    _semer(conn)
    with httpx.Client(transport=_transport([])) as c:
        collecter(_Moteur(conn), c, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    for sql in (
        "UPDATE observations_external SET value = 0",
        "DELETE FROM observations_external",
        "TRUNCATE observations_external",
    ):
        with pytest.raises(DBAPIError), conn.begin_nested():
            conn.execute(text(sql))
    assert _compte(conn) == 817


@pytest.mark.db
def test_rejeu_des_previsions_ignore_la_source_voisines(conn: Connection, tmp_path: Path) -> None:
    import wsb.providers  # noqa: F401  # enregistre les adaptateurs
    from wsb.pipeline.persistance_previsions import normaliser_previsions

    _semer(conn)
    with httpx.Client(transport=_transport([])) as c:
        collecter(_Moteur(conn), c, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    bilan = normaliser_previsions(
        conn, load_registry(), depuis=datetime(2026, 12, 1, tzinfo=UTC), racine=tmp_path
    )
    assert bilan.payloads == 0 and not bilan.echecs


@pytest.mark.db
def test_downgrade_0017_refuse_si_observations_externes_non_vides(
    conn: Connection, tmp_path: Path
) -> None:
    cfg = Config(str(CONFIG_DIR.parent / "alembic.ini"))
    cfg.attributes["connection"] = conn
    command.upgrade(cfg, "head")
    _semer(conn)
    with httpx.Client(transport=_transport([])) as c:
        collecter(_Moteur(conn), c, MAINTENANT, racine=tmp_path)  # type: ignore[arg-type]
    with pytest.raises(DBAPIError, match="downgrade refusé"), conn.begin_nested():
        command.downgrade(cfg, "0016")


# --- Job planifié ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statuts", "attendu"),
    [
        (
            {200: 2, 500: 1},
            "3 appels, 2 nouveaux payloads, 10 lignes ; 0 échecs de parse, "
            "0 échecs réseau ; HTTP [200: 2, 500: 1]",
        ),
        ({500: 3}, None),
    ],
)
def test_job_voisines(
    statuts: dict[int, int], attendu: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections import Counter

    from wsb import voisines
    from wsb.ordonnancement import JOBS

    def faux(_engine: object, _client: object, _maintenant: datetime) -> Bilan:
        return Bilan(appels=3, nouveaux=2, statuts=Counter(statuts), inserees=10)

    monkeypatch.setattr(voisines, "collecter", faux)
    if attendu is None:
        with pytest.raises(FetchError, match="aucun HTTP 200"):
            JOBS["voisines"](None, MAINTENANT)  # type: ignore[arg-type]
    else:
        assert JOBS["voisines"](None, MAINTENANT) == attendu  # type: ignore[arg-type]
