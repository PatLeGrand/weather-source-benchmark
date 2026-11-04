"""Contrat commun des adaptateurs fournisseurs (issue #49).

Un adaptateur sert un fournisseur de config/providers.yaml, instancié pour une source
(fournisseur/modèle). Il fait deux choses, séparées pour que le brut soit archivé avant
toute interprétation :

- `fetch(location)` interroge le fournisseur et rend des `RawPayload`, tels que reçus, clé
  masquée. Rien n'est filtré : une réponse en erreur est aussi archivée.
- `parse(payload)` extrait des `ForecastPoint`, sans réseau, pour être testé sur des payloads
  enregistrés. Les valeurs restent dans l'unité et la sémantique du fournisseur : conversion
  et fenêtres sont appliquées par la normalisation (#57), d'après le registre.

Tout écart (champ manquant ou renommé, variable non déclarée, heure non UTC, doublon) lève
`PayloadError` : jamais de résultat partiel silencieux.
"""

import hashlib
import json
import logging
import math
import os
import re
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, ClassVar, Self
from urllib.parse import quote, quote_plus, unquote_plus, urlsplit

import httpx
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBytes,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    model_validator,
)

from wsb.registry import Registre, Slug, Source

HASH_VERSION = 1
MASQUE = "***"
USER_AGENT = (
    "weather-source-benchmark/0.1 (+https://github.com/PatLeGrand/weather-source-benchmark)"
)


class PayloadError(ValueError):
    """Payload inattendu : champ manquant ou renommé, valeur hors contrat."""


class SecretError(RuntimeError):
    """Clé absente de l'environnement, ou présente dans ce qui serait archivé."""


class FetchError(RuntimeError):
    """Échec réseau, sans réponse à archiver ; le message ne contient jamais l'URL."""


CLE_MIN = 8  # en dessous, la recherche de la clé dans le corps n'a plus de sens


def _formes_du_secret(secret: str, parametre: str) -> set[str]:
    """Formes sous lesquelles une réponse peut renvoyer la clé : brute, encodée pour une URL
    (comme httpx ou un serveur l'écrirait), échappée en JSON.

    `_contient_secret` les compare en plus sans casse et après décodage `%xx` / `+`.
    Contrôle non exhaustif : une clé renvoyée en base64 ou autrement transformée n'est pas
    détectée (limite documentée dans architecture-reference §11.3)."""
    encodee_httpx = str(httpx.URL("https://x/", params={parametre: secret}).query, "ascii")
    return {
        secret,
        quote(secret, safe=""),
        quote_plus(secret),
        encodee_httpx.split("=", 1)[1],
        json.dumps(secret)[1:-1],
        json.dumps(secret).replace("/", "\\/")[1:-1],
    }


def _contient_secret(secret: str, parametre: str, *textes: str | bytes) -> bool:
    """La clé, sous une de ses formes, figure-t-elle dans un des textes ? Comparaison sans
    casse, sur le texte tel quel et décodé (`%2d` minuscule, `+`). Les octets sont lus en
    latin-1 : une clé ASCII s'y retrouve quel que soit l'encodage réel du corps."""
    brutes = _formes_du_secret(secret, parametre)
    # Une clé non ASCII écrite en UTF-8 dans le corps, vue à travers le décodage latin-1.
    formes = {g.casefold() for f in brutes for g in (f, f.encode().decode("latin-1"))}
    for texte in textes:
        brut = texte.decode("latin-1") if isinstance(texte, bytes) else texte
        for vue in (brut, unquote_plus(brut, encoding="latin-1")):
            plie = vue.casefold()
            if any(f in plie for f in formes):
                return True
    return False


class _SansRequetesHttpx(logging.Filter):
    """httpx journalise l'URL complète (clé comprise) à INFO : ces lignes ne sortent jamais."""

    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.WARNING


logging.getLogger("httpx").addFilter(_SansRequetesHttpx())
# httpcore journalise sur des loggers enfants, qu'un filtre ne couvre pas : le niveau, si.
logging.getLogger("httpcore").setLevel(logging.WARNING)


def _utc(v: datetime) -> datetime:
    if v.utcoffset() != timedelta(0):
        raise ValueError(f"heure non UTC : {v.isoformat()}")
    return v.astimezone(UTC)


UtcDatetime = Annotated[AwareDatetime, AfterValidator(_utc)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Location(_Strict):
    """Point de prévision ; le référentiel (#38) en sera la source."""

    id: Slug
    lat: Annotated[float, Field(ge=-90, le=90)]
    lon: Annotated[float, Field(ge=-180, le=180)]


class RawPayload(_Strict):
    """Une réponse HTTP telle que reçue, prête pour l'archive brute (#39)."""

    source_id: StrictStr
    location_id: Slug
    fetched_at: UtcDatetime
    url: StrictStr  # clé masquée
    http_status: StrictInt
    body: StrictBytes
    hash_version: StrictInt = HASH_VERSION

    @property
    def sha256(self) -> str:
        """Identifiant de contenu : même réponse au même appel → même hash, quel que soit
        `fetched_at` (idempotence de l'archive). Champs préfixés par leur longueur."""
        h = hashlib.sha256()
        for part in (
            str(self.hash_version).encode(),
            self.source_id.encode(),
            self.location_id.encode(),
            self.url.encode(),
            str(self.http_status).encode(),
            self.body,
        ):
            h.update(len(part).to_bytes(8, "big"))
            h.update(part)
        return h.hexdigest()

    def json_body(self) -> Any:
        """Corps décodé en JSON ; `PayloadError` si la réponse n'est pas un 200 JSON."""
        if self.http_status != 200:
            raise PayloadError(f"{self.source_id} : réponse HTTP {self.http_status}")
        try:
            return json.loads(self.body)
        except ValueError as e:  # décodage, syntaxe, entier > 4300 chiffres (Python ≥ 3.11)
            raise PayloadError(f"{self.source_id} : corps non JSON ({e})") from None
        except RecursionError:  # JSON imbriqué au-delà de la pile Python
            raise PayloadError(f"{self.source_id} : corps JSON trop imbriqué") from None


class ForecastPoint(_Strict):
    """Une valeur prévue, dans l'unité et la sémantique déclarées au registre."""

    source_id: StrictStr
    location_id: Slug
    variable: StrictStr
    issued_at: UtcDatetime | None  # None seulement si source_heure_run = aucune
    valid_time: UtcDatetime  # heure étiquetée par le fournisseur
    value: StrictFloat
    unite_source: StrictStr

    @model_validator(mode="after")
    def _coherent(self) -> Self:
        if not math.isfinite(self.value):
            raise ValueError(f"valeur non finie : {self.value}")
        if self.issued_at is not None and self.valid_time < self.issued_at:
            raise ValueError("valid_time antérieure à issued_at")
        return self


class ProviderAdapter(ABC):
    """Base des adaptateurs ; une sous-classe par fournisseur, enregistrée par `register`."""

    fournisseur_id: ClassVar[str]

    def __init__(
        self,
        source: Source,
        client: httpx.Client,
        *,
        env: Mapping[str, str] = os.environ,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        if source.fournisseur_id != self.fournisseur_id:
            raise ValueError(f"{type(self).__name__} ne sert pas {source.id}")
        self.source = source
        self._client = client
        self._env = env
        self._now = now

    @abstractmethod
    def fetch(self, location: Location) -> list[RawPayload]:
        """Tous les appels nécessaires pour une source et un lieu (GeoMet : un par couche)."""

    @abstractmethod
    def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
        """Extraction propre au fournisseur ; toute erreur y devient `PayloadError`."""

    def parse(self, payload: RawPayload) -> list[ForecastPoint]:
        """`_parse`, puis contrôle de chaque point contre le registre."""
        if payload.source_id != self.source.id:
            raise PayloadError(f"payload de {payload.source_id} donné à {self.source.id}")
        try:
            points = self._parse(payload)
        except PayloadError:
            raise
        except (
            ValidationError,
            KeyError,
            IndexError,
            TypeError,
            ValueError,
            OverflowError,
            RecursionError,
        ) as e:
            # `d["hourly"]`, `[0]`, `float(10**400)`, structure trop imbriquée dans un
            # `_parse` : même erreur bruyante, jamais un plantage de la collecte.
            raise PayloadError(f"{self.source.id} : payload non conforme\n{e!r}") from None
        if not points:
            # Une couche ou une variable peut manquer (GeoMet : un appel par couche),
            # mais un payload qui ne donne rien est une erreur, pas un succès vide.
            raise PayloadError(f"{self.source.id} : aucun point extrait")
        vus: set[tuple[str, datetime]] = set()
        sans_heure_run = self.source.fournisseur.source_heure_run == "aucune"
        for p in points:
            declaree = self.source.variables_connues.get(p.variable)
            if p.source_id != self.source.id or p.location_id != payload.location_id:
                raise PayloadError(
                    f"{self.source.id} : point d'une autre source ou d'un autre lieu"
                )
            if declaree is None:
                raise PayloadError(f"{self.source.id} : variable non déclarée {p.variable!r}")
            if p.unite_source != declaree.unite_source:
                raise PayloadError(
                    f"{self.source.id}.{p.variable} : unité {p.unite_source!r}, "
                    f"registre {declaree.unite_source!r}"
                )
            if (p.issued_at is None) != sans_heure_run:
                raise PayloadError(f"{self.source.id} : issued_at incohérent avec le registre")
            if (p.variable, p.valid_time) in vus:
                raise PayloadError(f"{self.source.id} : doublon {p.variable} {p.valid_time}")
            vus.add((p.variable, p.valid_time))
        return points

    def point(
        self,
        payload: RawPayload,
        variable: str,
        issued_at: datetime | None,
        valid_time: datetime,
        value: object,
    ) -> ForecastPoint:
        """Raccourci pour `_parse` : unité prise au registre, valeur JSON numérique exigée."""
        declaree = self.source.variables_connues.get(variable)
        if declaree is None:
            raise PayloadError(f"{self.source.id} : variable non déclarée {variable!r}")
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise PayloadError(f"{self.source.id}.{variable} : valeur non numérique {value!r}")
        try:
            value = float(value)
        except OverflowError:  # entier JSON hors des flottants, ex. 1e400 écrit en entier
            raise PayloadError(f"{self.source.id}.{variable} : valeur hors bornes") from None
        return ForecastPoint(
            source_id=self.source.id,
            location_id=payload.location_id,
            variable=variable,
            issued_at=issued_at,
            valid_time=valid_time,
            value=value,
            unite_source=declaree.unite_source,
        )

    def _get(self, location: Location, params: Mapping[str, str | int]) -> RawPayload:
        """Seul chemin réseau : GET HTTPS, clé ajoutée puis masquée par nom exact (#82)."""
        query: dict[str, str | int] = {**self.source.parametres, **params}
        cle = self.source.fournisseur.cle
        secret: str | None = None
        if cle is not None:
            secret = self._env.get(cle.variable_env)
            if not secret:
                raise SecretError(f"{self.source.id} : variable {cle.variable_env} absente")
            if len(secret) < CLE_MIN:
                raise SecretError(f"{self.source.id} : {cle.variable_env} trop courte")
            if secret != secret.strip():
                # Fréquent avec un .env mal formé : la clé partirait avec l'espace, et la
                # recherche de la clé nue dans l'archive la manquerait.
                raise SecretError(f"{self.source.id} : {cle.variable_env} bordée d'espaces")
            if cle.parametre in query:
                raise SecretError(f"{self.source.id} : {cle.parametre} fourni hors de la clé")
        # url_base est sans requête (garanti par le registre) : rien n'est écrasé ici.
        base = str(self.source.fournisseur.url_base)
        url = httpx.URL(base, params={**query, **({cle.parametre: secret} if cle else {})})
        if url.scheme != "https":
            raise SecretError(f"{self.source.id} : appel non HTTPS refusé")
        fetched_at = self._now()
        try:
            # Jamais de redirection : la clé suivrait vers un autre hôte, ou en HTTP.
            response = self._client.get(
                url, headers={"User-Agent": USER_AGENT}, follow_redirects=False
            )
        except httpx.HTTPError as e:
            # L'exception porte l'URL réelle, clé comprise : on ne la propage pas.
            raise FetchError(f"{self.source.id} : {type(e).__name__}") from None
        masquee = str(httpx.URL(base, params={**query, **({cle.parametre: MASQUE} if cle else {})}))
        if secret is not None and _contient_secret(
            secret, cle.parametre if cle else "", masquee, response.content
        ):
            raise SecretError(f"{self.source.id} : la clé apparaîtrait dans l'archive")
        return RawPayload(
            source_id=self.source.id,
            location_id=location.id,
            fetched_at=fetched_at,
            url=masquee,
            http_status=response.status_code,
            body=response.content,
        )


def check_archivable(
    payload: RawPayload, registre: Registre, env: Mapping[str, str] = os.environ
) -> None:
    """Garde à l'écriture de l'archive brute (#39), indépendante de l'adaptateur qui a produit
    le payload : `SecretError` si l'archiver pourrait y figer une clé.

    - l'URL est en HTTPS, sans identifiants (même vides) ni fragment ;
    - tout paramètre d'authentification déclaré au registre (nom comparé sans casse, plus
      strict que le masquage par nom exact) vaut `MASQUE` ; celui de la source y figure une
      seule fois, masqué ; aucun n'apparaît en paramètre de chemin (`;appid=`) ;
    - aucune clé présente dans `env` n'apparaît dans l'URL ni dans le corps
      (`_contient_secret`, non exhaustif). Ce contrôle-là dépend de `env` : sans les
      variables de clé il ne voit rien, alors que les précédents s'appliquent toujours.

    Les messages ne contiennent jamais la clé ni l'URL."""
    try:
        source = registre.source(payload.source_id)
    except KeyError:
        raise SecretError(f"{payload.source_id} : source inconnue du registre") from None
    try:
        url = httpx.URL(payload.url)
        autorite = urlsplit(payload.url).netloc
    except (httpx.InvalidURL, ValueError):
        raise SecretError(f"{source.id} : URL archivée illisible") from None
    if url.scheme != "https" or "@" in autorite or url.fragment:
        raise SecretError(f"{source.id} : URL archivée non HTTPS, avec identifiants ou fragment")

    # Découpage plus large que celui de httpx (`;` aussi) : un paramètre caché derrière un
    # séparateur exotique est contrôlé quand même, sans dépendre de la clé dans `env`.
    paires = [
        (unquote_plus(nom), unquote_plus(valeur))
        for morceau in re.split(r"[&;]", url.query.decode("ascii"))
        if morceau
        for nom, _, valeur in [morceau.partition("=")]
    ]
    cles = [f.cle for f in registre.fournisseurs.values() if f.cle is not None]
    noms = {c.parametre.casefold() for c in cles}
    for nom, valeur in paires:
        if nom.casefold() in noms and valeur != MASQUE:
            raise SecretError(f"{source.id} : paramètre {nom!r} non masqué")
    chemin = unquote_plus(url.path).casefold()
    for nom in noms:
        if re.search(rf"[;&]{re.escape(nom)}=", chemin):
            raise SecretError(f"{source.id} : paramètre {nom!r} dans le chemin")
    propre = source.fournisseur.cle
    if propre is not None:
        nom_propre = propre.parametre.casefold()
        valeurs = [v for n, v in paires if n.casefold() == nom_propre]
        if valeurs != [MASQUE]:
            raise SecretError(f"{source.id} : {propre.parametre} absent, dupliqué ou non masqué")

    for c in cles:
        secret = (env.get(c.variable_env) or "").strip()  # on cherche la clé nue
        if len(secret) < CLE_MIN:
            continue  # clé absente ici : rien à chercher ; trop courte : `_get` l'a refusée
        if _contient_secret(secret, c.parametre, payload.url, payload.body):
            raise SecretError(f"{source.id} : la clé {c.variable_env} apparaîtrait dans l'archive")


def make_client(timeout_s: float = 30.0) -> httpx.Client:
    """Client par défaut : délai borné, pas de redirection suivie (pas de repli en HTTP)."""
    return httpx.Client(timeout=timeout_s, follow_redirects=False)


_ADAPTERS: dict[str, type[ProviderAdapter]] = {}


def register[A: type[ProviderAdapter]](cls: A) -> A:
    """Décorateur : associe la classe à son `fournisseur_id` (un seul adaptateur par id)."""
    fid = getattr(cls, "fournisseur_id", None)
    if not isinstance(fid, str):
        raise TypeError(f"{cls.__name__} : attribut de classe `fournisseur_id` manquant")
    if fid in _ADAPTERS and _ADAPTERS[fid] is not cls:
        raise ValueError(f"adaptateur déjà enregistré pour {fid!r}")
    _ADAPTERS[fid] = cls
    return cls


def adapter_for(source: Source, client: httpx.Client, **kwargs: Any) -> ProviderAdapter:
    """Instancie l'adaptateur du fournisseur de `source`."""
    try:
        cls = _ADAPTERS[source.fournisseur_id]
    except KeyError:
        raise KeyError(f"aucun adaptateur pour {source.fournisseur_id!r}") from None
    return cls(source, client, **kwargs)


def missing_adapters(registre: Registre) -> list[str]:
    """Fournisseurs du registre sans adaptateur enregistré."""
    return sorted(set(registre.fournisseurs) - set(_ADAPTERS))
