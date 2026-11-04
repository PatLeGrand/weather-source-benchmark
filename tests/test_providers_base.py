"""Tests du contrat ProviderAdapter (#49), sans réseau : transport httpx simulé."""

import json
import logging
from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import BaseModel, ValidationError

from wsb.providers import base
from wsb.providers.base import (
    FetchError,
    ForecastPoint,
    Location,
    PayloadError,
    ProviderAdapter,
    RawPayload,
    SecretError,
    adapter_for,
    check_archivable,
    missing_adapters,
    register,
)
from wsb.registry import Registre, Source, load_registry

T0 = datetime(2026, 11, 4, 12, tzinfo=UTC)
MTL = Location(id="montreal", lat=45.5, lon=-73.6)
CLE = "cle-secrete-0123456789"


@pytest.fixture(scope="module")
def registre() -> Registre:
    return load_registry()


@pytest.fixture(autouse=True)
def adaptateurs_isoles(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(base, "_ADAPTERS", {})


class _Heure(BaseModel):
    dt: int
    temp: float


class _Reponse(BaseModel):
    list: list[_Heure]


class FakeOwm(ProviderAdapter):
    """Adaptateur minimal sur le modèle d'OpenWeatherMap (clé dans l'URL, pas d'heure de run)."""

    fournisseur_id = "openweathermap"

    def fetch(self, location: Location) -> list[RawPayload]:
        return [self._get(location, {"lat": str(location.lat), "lon": str(location.lon)})]

    def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
        rep = _Reponse.model_validate(payload.json_body())
        return [
            self.point(payload, "temperature_2m", None, datetime.fromtimestamp(h.dt, UTC), h.temp)
            for h in rep.list
        ]


def _owm(
    registre: Registre,
    handler: Any,
    env: dict[str, str] | None = None,
) -> FakeOwm:
    source = next(s for s in registre.sources() if s.fournisseur_id == "openweathermap")
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return FakeOwm(source, client, env={"OWM_API_KEY": CLE} if env is None else env, now=lambda: T0)


def _corps(*heures: tuple[int, Any]) -> bytes:
    return json.dumps({"list": [{"dt": dt, "temp": t} for dt, t in heures]}).encode()


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=_corps((int(T0.timestamp()) + 3600, 5.5)))


# --- fetch : clé, masquage, archivage ---------------------------------------------------


def test_fetch_envoie_la_cle_mais_ne_l_archive_pas(registre: Registre) -> None:
    vues: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        vues.append(request)
        return _ok(request)

    [p] = _owm(registre, handler).fetch(MTL)
    assert vues[0].url.params["appid"] == CLE
    assert vues[0].headers["User-Agent"].startswith("weather-source-benchmark/")
    assert CLE not in p.url and CLE.encode() not in p.body
    assert httpx.URL(p.url).params["appid"] == "***"
    assert p.fetched_at == T0 and p.http_status == 200 and p.location_id == "montreal"


def test_cle_absente_refusee_avant_tout_appel(registre: Registre) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("aucun appel attendu")

    with pytest.raises(SecretError, match="OWM_API_KEY"):
        _owm(registre, handler, env={}).fetch(MTL)


def test_cle_renvoyee_par_le_fournisseur_jamais_archivee(registre: Registre) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, content=f'{{"message": "bad key {CLE}"}}'.encode())

    with pytest.raises(SecretError, match="archive"):
        _owm(registre, handler).fetch(MTL)


def test_parametre_de_cle_ne_peut_pas_etre_force(registre: Registre) -> None:
    adapter = _owm(registre, _ok)
    with pytest.raises(SecretError, match="appid"):
        adapter._get(MTL, {"appid": "autre"})


def test_reponse_en_erreur_archivee_mais_pas_parsee(registre: Registre) -> None:
    adapter = _owm(registre, lambda r: httpx.Response(503, content=b"maintenance"))
    [p] = adapter.fetch(MTL)
    assert p.http_status == 503 and p.body == b"maintenance"
    with pytest.raises(PayloadError, match="503"):
        adapter.parse(p)


def test_hash_stable_hors_fetched_at(registre: Registre) -> None:
    [a] = _owm(registre, _ok).fetch(MTL)
    b = a.model_copy(update={"fetched_at": T0 + timedelta(hours=2)})
    c = a.model_copy(update={"body": a.body + b" "})
    assert a.sha256 == b.sha256 != c.sha256
    assert len(a.sha256) == 64


# --- parse : contrôles contre le registre -----------------------------------------------


def test_parse_nominal(registre: Registre) -> None:
    adapter = _owm(registre, _ok)
    [p] = adapter.parse(adapter.fetch(MTL)[0])
    assert p.variable == "temperature_2m" and p.value == 5.5 and p.unite_source == "degC"
    assert p.valid_time == T0 + timedelta(hours=1) and p.issued_at is None


@pytest.mark.parametrize(
    "corps",
    [
        b'{"list": [{"dt": 1, "temperature": 5}]}',  # champ renommé
        b'{"items": []}',  # racine renommée
        b"pas du json",
    ],
)
def test_payload_non_conforme_leve_bruyamment(registre: Registre, corps: bytes) -> None:
    adapter = _owm(registre, lambda r: httpx.Response(200, content=corps))
    with pytest.raises(PayloadError):
        adapter.parse(adapter.fetch(MTL)[0])


def test_doublon_refuse(registre: Registre) -> None:
    dt = int(T0.timestamp())
    adapter = _owm(registre, lambda r: httpx.Response(200, content=_corps((dt, 1), (dt, 2))))
    with pytest.raises(PayloadError, match="doublon"):
        adapter.parse(adapter.fetch(MTL)[0])


@pytest.mark.parametrize("valeur", [True, "5", None, float("nan")])
def test_valeur_non_numerique_ou_non_finie_refusee(registre: Registre, valeur: Any) -> None:
    adapter = _owm(registre, _ok)
    p = adapter.fetch(MTL)[0]
    with pytest.raises((PayloadError, ValidationError)):
        adapter.point(p, "temperature_2m", None, T0, valeur)


def test_variable_non_declaree_refusee(registre: Registre) -> None:
    adapter = _owm(registre, _ok)
    with pytest.raises(PayloadError, match="non déclarée"):
        adapter.point(adapter.fetch(MTL)[0], "uv_index", None, T0, 3)


def test_issued_at_exige_si_le_registre_donne_l_heure_du_run(registre: Registre) -> None:
    source = registre.source("open-meteo/gfs_global")

    class FakeOpenMeteo(ProviderAdapter):
        fournisseur_id = "open-meteo"

        def fetch(self, location: Location) -> list[RawPayload]:
            return []

        def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
            return [self.point(payload, "temperature_2m", None, T0, 1.0)]

    adapter = FakeOpenMeteo(source, httpx.Client())
    payload = RawPayload(
        source_id=source.id,
        location_id="montreal",
        fetched_at=T0,
        url="https://x",
        http_status=200,
        body=b"{}",
    )
    with pytest.raises(PayloadError, match="issued_at"):
        adapter.parse(payload)


def test_payload_d_une_autre_source_refuse(registre: Registre) -> None:
    adapter = _owm(registre, _ok)
    autre = adapter.fetch(MTL)[0].model_copy(update={"source_id": "open-meteo/gfs_global"})
    with pytest.raises(PayloadError, match="donné à"):
        adapter.parse(autre)


# --- modèles : UTC et strict ------------------------------------------------------------


def test_heure_non_utc_refusee() -> None:
    est = timezone(timedelta(hours=-5))
    commun: dict[str, Any] = {
        "source_id": "s",
        "location_id": "l",
        "variable": "v",
        "value": 1.0,
        "unite_source": "u",
    }
    with pytest.raises(ValidationError, match="UTC"):
        ForecastPoint(**commun, issued_at=None, valid_time=datetime(2026, 1, 1, tzinfo=est))
    with pytest.raises(ValidationError):
        ForecastPoint(**commun, issued_at=None, valid_time=datetime(2026, 1, 1))  # noqa: DTZ001 (naïve)
    with pytest.raises(ValidationError, match="antérieure"):
        ForecastPoint(**commun, issued_at=T0, valid_time=T0 - timedelta(hours=1))


def test_champ_inconnu_refuse() -> None:
    with pytest.raises(ValidationError):
        Location.model_validate({"id": "x", "lat": 1.0, "lon": 2.0, "alt": 3})


# --- registre dynamique -----------------------------------------------------------------


def test_registre_dynamique(registre: Registre) -> None:
    assert "openweathermap" in missing_adapters(registre)
    register(FakeOwm)
    assert "openweathermap" not in missing_adapters(registre)
    source: Source = next(s for s in registre.sources() if s.fournisseur_id == "openweathermap")
    assert isinstance(adapter_for(source, httpx.Client()), FakeOwm)

    class Autre(FakeOwm):
        pass

    with pytest.raises(ValueError, match="déjà enregistré"):
        register(Autre)
    with pytest.raises(KeyError, match="open-meteo"):
        adapter_for(registre.source("open-meteo/gfs_global"), httpx.Client())


def test_adaptateur_refuse_une_source_d_un_autre_fournisseur(registre: Registre) -> None:
    with pytest.raises(ValueError, match="ne sert pas"):
        FakeOwm(registre.source("open-meteo/gfs_global"), httpx.Client())


# --- retours de relecture : fuites indirectes, contrat strict ---------------------------

CLE_SPECIALE = "ab+c/d==&e f"


@pytest.mark.parametrize(
    "echo",
    [
        CLE_SPECIALE,
        "ab%2Bc%2Fd%3D%3D%26e%20f",  # encodage pourcentage strict
        "ab%2Bc%2Fd%3D%3D%26e+f",  # encodage formulaire / httpx
        "ab+c\\/d==&e f",  # échappement JSON de `/`
    ],
)
def test_cle_encodee_renvoyee_jamais_archivee(registre: Registre, echo: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, content=f'{{"message": "bad ?appid={echo}"}}'.encode())

    with pytest.raises(SecretError, match="archive"):
        _owm(registre, handler, env={"OWM_API_KEY": CLE_SPECIALE}).fetch(MTL)


def test_cle_trop_courte_refusee(registre: Registre) -> None:
    with pytest.raises(SecretError, match="trop courte"):
        _owm(registre, _ok, env={"OWM_API_KEY": "abc"}).fetch(MTL)


def test_redirection_jamais_suivie(registre: Registre) -> None:
    vues: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        vues.append(request.url)
        return httpx.Response(302, headers={"Location": "http://ailleurs.example/x"})

    source = next(s for s in registre.sources() if s.fournisseur_id == "openweathermap")
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    adapter = FakeOwm(source, client, env={"OWM_API_KEY": CLE}, now=lambda: T0)
    [p] = adapter.fetch(MTL)
    assert len(vues) == 1 and p.http_status == 302
    with pytest.raises(PayloadError, match="302"):
        adapter.parse(p)


def test_logs_httpx_sans_cle(registre: Registre, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        _owm(registre, _ok).fetch(MTL)
    assert CLE not in caplog.text


def test_erreur_reseau_sans_url(registre: Registre) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("délai", request=request)

    with pytest.raises(FetchError) as exc:
        _owm(registre, handler).fetch(MTL)
    assert CLE not in str(exc.value) and exc.value.__cause__ is None


def test_erreur_python_du_parse_devient_payload_error(registre: Registre) -> None:
    class Fragile(FakeOwm):
        def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
            return [self.point(payload, "temperature_2m", None, T0, payload.json_body()["x"])]

    source = next(s for s in registre.sources() if s.fournisseur_id == "openweathermap")
    client = httpx.Client(transport=httpx.MockTransport(_ok))
    adapter = Fragile(source, client, env={"OWM_API_KEY": CLE}, now=lambda: T0)
    with pytest.raises(PayloadError, match="KeyError"):
        adapter.parse(adapter.fetch(MTL)[0])


@pytest.mark.parametrize(
    ("corps", "message"),
    [
        (b"[" * 100_000 + b"]" * 100_000, "imbriqué"),
        (b"1" + b"0" * 5000, "non JSON"),  # au-delà de la limite de chiffres des int
    ],
)
def test_json_hostile_devient_payload_error(registre: Registre, corps: bytes, message: str) -> None:
    adapter = _owm(registre, lambda r: httpx.Response(200, content=corps))
    [p] = adapter.fetch(MTL)
    with pytest.raises(PayloadError, match=message):
        p.json_body()
    with pytest.raises(PayloadError, match=message):
        adapter.parse(p)


def test_entier_hors_flottants_devient_payload_error(registre: Registre) -> None:
    corps = b'{"list": [{"dt": 1793793600, "temp": 1' + b"0" * 400 + b"}]}"
    adapter = _owm(registre, lambda r: httpx.Response(200, content=corps))
    with pytest.raises(PayloadError):
        adapter.parse(adapter.fetch(MTL)[0])


def test_point_entier_hors_flottants_refuse(registre: Registre) -> None:
    adapter = _owm(registre, _ok)
    [p] = adapter.fetch(MTL)
    with pytest.raises(PayloadError, match="hors bornes"):
        adapter.point(p, "temperature_2m", None, T0, 10**400)


def test_recursion_dans_parse_devient_payload_error(registre: Registre) -> None:
    class Recursif(FakeOwm):
        def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
            raise RecursionError("maximum recursion depth exceeded")

    source = next(s for s in registre.sources() if s.fournisseur_id == "openweathermap")
    client = httpx.Client(transport=httpx.MockTransport(_ok))
    adapter = Recursif(source, client, env={"OWM_API_KEY": CLE}, now=lambda: T0)
    with pytest.raises(PayloadError, match="RecursionError"):
        adapter.parse(adapter.fetch(MTL)[0])


def test_payload_sans_point_refuse(registre: Registre) -> None:
    adapter = _owm(registre, lambda r: httpx.Response(200, content=b'{"list": []}'))
    with pytest.raises(PayloadError, match="aucun point"):
        adapter.parse(adapter.fetch(MTL)[0])


def test_offset_nul_hors_utc_accepte_et_ramene_en_utc() -> None:
    londres = datetime(2026, 1, 15, 12, tzinfo=ZoneInfo("Europe/London"))
    p = ForecastPoint(
        source_id="s",
        location_id="l",
        variable="v",
        issued_at=None,
        valid_time=londres,
        value=1.0,
        unite_source="u",
    )
    assert p.valid_time.tzinfo is UTC


def test_register_sans_fournisseur_id() -> None:
    class SansId(ProviderAdapter):
        pass

    with pytest.raises(TypeError, match="fournisseur_id"):
        register(SansId)


# --- garde à l'écriture de l'archive (#82) ----------------------------------------------


def _brut(registre: Registre, fournisseur: str, url: str, body: bytes = b"{}") -> RawPayload:
    source = next(s for s in registre.sources() if s.fournisseur_id == fournisseur)
    return RawPayload(
        source_id=source.id,
        location_id="montreal",
        fetched_at=T0,
        url=url,
        http_status=200,
        body=body,
    )


OWM_URL = "https://api.openweathermap.org/data/2.5/forecast?lat=45.5&lon=-73.6"
AUTRE_CLE = "autre-cle-9876543210"
ENV = {"OWM_API_KEY": CLE, "WEATHERAPI_KEY": AUTRE_CLE}


def test_garde_accepte_le_payload_d_un_fetch(registre: Registre) -> None:
    [p] = _owm(registre, _ok).fetch(MTL)
    check_archivable(p, registre, env=ENV)


def test_garde_accepte_une_source_sans_cle(registre: Registre) -> None:
    p = _brut(registre, "open-meteo", "https://api.open-meteo.com/v1/forecast?latitude=45.5")
    check_archivable(p, registre, env=ENV)


@pytest.mark.parametrize(
    "requete",
    [
        "&appid=" + CLE,  # clé en clair
        "&appid=xyz",  # valeur quelconque non masquée
        "&APPID=***&appid=***",  # doublon (dont variante de casse)
        "&APPID=xyz&appid=***",  # variante de casse non masquée
        "",  # paramètre de la source absent
        "&appid=***&key=xyz",  # paramètre d'un autre fournisseur non masqué
        "&appid=***;key=xyz",  # séparateur `;`, que httpx ne découpe pas
        "&appid=***&%61ppid=xyz",  # nom encodé en pourcentage
    ],
)
def test_garde_refuse_un_parametre_d_auth_non_masque(registre: Registre, requete: str) -> None:
    p = _brut(registre, "openweathermap", OWM_URL + requete)
    with pytest.raises(SecretError) as exc:
        check_archivable(p, registre, env={})
    assert CLE not in str(exc.value)


@pytest.mark.parametrize(
    "url",
    [
        "http://api.openweathermap.org/data/2.5/forecast?appid=***",
        # Concaténé pour que gitleaks (url-credentials) ne voie pas un faux secret.
        "https://moi:" + "x" * 6 + "@api.openweathermap.org/data/2.5/forecast?appid=***",
        "https://api.openweathermap.org/data/2.5/forecast?appid=***#appid=xyz",
        "https://@api.openweathermap.org/data/2.5/forecast?appid=***",
    ],
)
def test_garde_refuse_http_et_identifiants(registre: Registre, url: str) -> None:
    with pytest.raises(SecretError, match="HTTPS"):
        check_archivable(_brut(registre, "openweathermap", url), registre, env={})


@pytest.mark.parametrize("fournisseur", ["openweathermap", "open-meteo"])
def test_garde_refuse_une_cle_connue_dans_le_corps(registre: Registre, fournisseur: str) -> None:
    url = OWM_URL + "&appid=***" if fournisseur == "openweathermap" else "https://x.example/"
    # La clé d'un autre fournisseur, échappée en JSON, dans le corps.
    corps = json.dumps({"echo": "autre-cle-9876543210"}).encode()
    p = _brut(registre, fournisseur, url, corps)
    with pytest.raises(SecretError, match="WEATHERAPI_KEY") as exc:
        check_archivable(p, registre, env=ENV)
    assert "autre-cle" not in str(exc.value)


def test_garde_refuse_une_cle_connue_ailleurs_dans_l_url(registre: Registre) -> None:
    p = _brut(registre, "openweathermap", OWM_URL + "&appid=***&q=" + CLE)
    with pytest.raises(SecretError, match="OWM_API_KEY"):
        check_archivable(p, registre, env=ENV)


def test_garde_refuse_une_source_inconnue(registre: Registre) -> None:
    p = _brut(registre, "open-meteo", "https://x.example/").model_copy(
        update={"source_id": "inconnu/x"}
    )
    with pytest.raises(SecretError, match="inconnue"):
        check_archivable(p, registre, env={})


def test_garde_refuse_une_url_illisible(registre: Registre) -> None:
    p = _brut(registre, "open-meteo", "https://x.example:abc/")
    with pytest.raises(SecretError, match="illisible"):
        check_archivable(p, registre, env={})


def test_garde_refuse_une_cle_encodee_dans_le_corps(registre: Registre) -> None:
    corps = b"bad ?appid=ab%2Bc%2Fd%3D%3D%26e%20f"
    p = _brut(registre, "openweathermap", OWM_URL + "&appid=***", corps)
    with pytest.raises(SecretError, match="OWM_API_KEY"):
        check_archivable(p, registre, env={"OWM_API_KEY": CLE_SPECIALE})


@pytest.mark.parametrize("cle", ["", "abc"])
def test_garde_ignore_une_cle_vide_ou_trop_courte(registre: Registre, cle: str) -> None:
    # Une clé trop courte matcherait n'importe quoi dans le corps ; `_get` la refuse déjà.
    p = _brut(registre, "openweathermap", OWM_URL + "&appid=***", b'{"abc": 1}')
    check_archivable(p, registre, env={"OWM_API_KEY": cle})


@pytest.mark.parametrize(
    "corps",
    [
        CLE.upper().encode(),  # majuscules
        b"cle%2dsecrete%2d0123456789",  # %xx minuscules
        b"CLE%2DSECRETE%2D0123456789",  # %XX sur une clé en majuscules
    ],
)
def test_garde_refuse_une_cle_transformee_dans_le_corps(registre: Registre, corps: bytes) -> None:
    p = _brut(registre, "openweathermap", OWM_URL + "&appid=***", corps)
    with pytest.raises(SecretError, match="OWM_API_KEY"):
        check_archivable(p, registre, env={"OWM_API_KEY": CLE})


def test_garde_refuse_une_cle_en_majuscules_dans_le_chemin(registre: Registre) -> None:
    url = f"https://api.openweathermap.org/data/2.5/{CLE.upper()}?lat=1&appid=***"
    with pytest.raises(SecretError, match="OWM_API_KEY"):
        check_archivable(_brut(registre, "openweathermap", url), registre, env={"OWM_API_KEY": CLE})


def test_garde_refuse_un_parametre_d_auth_dans_le_chemin(registre: Registre) -> None:
    url = "https://api.openweathermap.org/data/2.5/forecast;appid=xyz?appid=***"
    with pytest.raises(SecretError, match="chemin"):
        check_archivable(_brut(registre, "openweathermap", url), registre, env={})


def test_garde_cherche_la_cle_sans_ses_espaces(registre: Registre) -> None:
    p = _brut(registre, "openweathermap", OWM_URL + "&appid=***", f"echo {CLE}".encode())
    with pytest.raises(SecretError, match="OWM_API_KEY"):
        check_archivable(p, registre, env={"OWM_API_KEY": f" {CLE}\n"})


def test_cle_bordee_d_espaces_refusee_avant_tout_appel(registre: Registre) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("aucun appel attendu")

    with pytest.raises(SecretError, match="espaces"):
        _owm(registre, handler, env={"OWM_API_KEY": CLE + "\n"}).fetch(MTL)


def test_fetch_refuse_une_cle_renvoyee_en_majuscules(registre: Registre) -> None:
    corps = f'{{"message": "bad key {CLE.upper()}"}}'.encode()
    with pytest.raises(SecretError, match="archive"):
        _owm(registre, lambda r: httpx.Response(401, content=corps)).fetch(MTL)


def test_garde_refuse_une_cle_non_ascii_en_utf8_dans_le_corps(registre: Registre) -> None:
    cle = "clé-secrète-0123456789"
    corps = json.dumps({"x": cle}, ensure_ascii=False).encode()
    p = _brut(registre, "openweathermap", OWM_URL + "&appid=***", corps)
    with pytest.raises(SecretError, match="OWM_API_KEY"):
        check_archivable(p, registre, env={"OWM_API_KEY": cle})


def test_garde_accepte_un_gros_corps_sans_cle(registre: Registre) -> None:
    corps = json.dumps({"hourly": list(range(200_000))}).encode()
    p = _brut(registre, "openweathermap", OWM_URL + "&appid=***", corps)
    check_archivable(p, registre, env=ENV)
