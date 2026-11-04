"""Enregistrement d'un envoi de la console : masquage puis identifiant (décision #30,
`docs/collecte.md`). Même algorithme sur le Pi (#43) et sur le VPS (#45)."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote_plus

HASH_VERSION = 1
MASQUE = "***"
CLES_SECRETES = frozenset({"password", "passkey", "key"})


class MasquageError(RuntimeError):
    """Un secret resterait visible après masquage : rien ne doit être écrit."""


def _cle(segment: str) -> str:
    return unquote_plus(segment.split("=", 1)[0]).strip().casefold()


def masquer(chaine: str) -> str:
    """Remplace par `***` la valeur des clés secrètes d'une chaîne `a=1&b=2` brute.

    Rien n'est décodé ni réencodé : les autres segments sont recopiés octet pour octet, et
    l'ordre comme les doublons sont conservés. Une clé encodée (`PASS%57ORD`) est reconnue."""
    segments = chaine.split("&")
    masques = [
        f"{s.split('=', 1)[0]}={MASQUE}" if "=" in s and _cle(s) in CLES_SECRETES else s
        for s in segments
    ]
    return "&".join(masques)


def _json(corps: str) -> dict[str, Any] | list[Any] | None:
    """Corps JSON (objet ou tableau), sinon None : il sera traité comme un formulaire."""
    try:
        valeur = json.loads(corps)
    except ValueError:
        return None
    return valeur if isinstance(valeur, dict | list) else None


def _masquer_json(valeur: Any) -> Any:
    """Toute valeur (chaîne, nombre, tableau, objet…) d'une clé secrète devient `***`."""
    if isinstance(valeur, dict):
        return {
            k: MASQUE if k.strip().casefold() in CLES_SECRETES else _masquer_json(v)
            for k, v in valeur.items()
        }
    if isinstance(valeur, list):
        return [_masquer_json(v) for v in valeur]
    return valeur


def _reste_un_secret_json(valeur: Any) -> bool:
    if isinstance(valeur, dict):
        return any(
            (k.strip().casefold() in CLES_SECRETES and v != MASQUE) or _reste_un_secret_json(v)
            for k, v in valeur.items()
        )
    if isinstance(valeur, list):
        return any(_reste_un_secret_json(v) for v in valeur)
    return False


def masquer_corps(corps: str) -> str:
    """Corps d'un POST (la console envoie en GET). Formulaire : comme une query, sans
    réencodage. JSON : clés secrètes masquées à toute profondeur, puis JSON réécrit en
    compact (ordre des clés conservé) ; c'est la seule entorse au brut intégral."""
    donnees = _json(corps)
    if donnees is None:
        return masquer(corps)
    return json.dumps(_masquer_json(donnees), ensure_ascii=False, separators=(",", ":"))


def _reste_un_secret(chaine: str) -> bool:
    """Contrôle structurel après masquage : une clé secrète dont la valeur n'est pas `***`.

    On ne cherche pas la valeur d'origine dans le texte : un mot de passe court (`0`)
    apparaîtrait ailleurs (`rainin=0`) et ferait perdre la mesure à tort."""
    return any(
        "=" in s and _cle(s) in CLES_SECRETES and s.split("=", 1)[1] != MASQUE
        for s in chaine.split("&")
    )


def secret_dans_texte(texte: str) -> bool:
    """Contrôle d'un texte archivé (enregistrement complet en JSON, ou corps brut).

    Le texte est lu comme JSON s'il en est, sinon comme formulaire. Dans un JSON, chaque
    chaîne (champs `query`, `body`… de l'enregistrement, à toute profondeur) est contrôlée de
    la même façon, car elle peut elle-même être une query ou un corps. Un JSON trop imbriqué
    pour être lu est considéré comme suspect : mieux vaut ne pas l'archiver que figer un
    secret."""
    try:
        return _secret_dans_texte(texte)
    except RecursionError:
        return True


def _secret_dans_texte(texte: str) -> bool:
    # JSON : lu seulement comme JSON (lu comme formulaire, `"PASSWORD=***"}` serait un faux
    # positif) ; ses chaînes sont contrôlées une à une. Sinon : formulaire ou query.
    donnees = _json(texte)
    if donnees is not None:
        return _secret_dans_valeur(donnees)
    try:
        scalaire = json.loads(texte)
    except ValueError:
        scalaire = None
    if isinstance(scalaire, str):  # chaîne JSON racine : `"PASSWORD=x"`
        return _secret_dans_texte(scalaire)
    return _reste_un_secret(texte)


def _secret_dans_valeur(valeur: Any) -> bool:
    if isinstance(valeur, str):
        return _secret_dans_texte(valeur)
    if isinstance(valeur, dict):
        return _reste_un_secret_json(valeur) or any(_secret_dans_valeur(v) for v in valeur.values())
    if isinstance(valeur, list):
        return any(_secret_dans_valeur(v) for v in valeur)
    return False


def _valeur(chaine: str, cle: str) -> str | None:
    for s in chaine.split("&"):
        if "=" in s and _cle(s) == cle:
            return unquote_plus(s.split("=", 1)[1])
    return None


def horodatage(instant: datetime) -> str:
    """`received_at` : ISO 8601 UTC à la microseconde, suffixe `Z` (format figé, il entre
    dans le hash quand `dateutc` manque)."""
    if instant.utcoffset() != timedelta(0):
        raise ValueError(f"heure non UTC : {instant.isoformat()}")
    return instant.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _dateutc_exploitable(query: str, corps: str) -> bool:
    valeur = _valeur(query, "dateutc")
    if valeur is None:
        valeur = _valeur(corps, "dateutc")
    return valeur is not None and valeur.strip().casefold() not in {"", "now"}


@dataclass(frozen=True, slots=True)
class Enregistrement:
    """Un envoi masqué, tel qu'écrit dans le tampon puis envoyé au VPS."""

    id: str
    hash_version: int
    station_id: str
    received_at: str
    clock_synced: bool
    monotonic_ns: int
    boot_id: str
    method: str
    path: str
    query: str
    body: str


def identifiant(
    station_id: str, method: str, path: str, query: str, body: str, received_at: str
) -> str:
    """sha256 du JSON canonique de `{station_id, method, path, query, body}` (déjà masqués),
    plus `received_at` si `dateutc` est absent, vide ou `now`."""
    objet = {"station_id": station_id, "method": method, "path": path, "query": query, "body": body}
    if not _dateutc_exploitable(query, body):
        objet["received_at"] = received_at
    canonique = json.dumps(objet, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonique.encode("utf-8")).hexdigest()


def enregistrer(
    *,
    station_id: str,
    method: str,
    path: str,
    query: str,
    body: bytes,
    recu_le: datetime,
    clock_synced: bool,
    monotonic_ns: int,
    boot_id: str,
) -> Enregistrement:
    """Masque la requête reçue et calcule son identifiant.

    Le corps est décodé en UTF-8 ; un octet invalide devient `\\xNN` (la console n'envoie que
    de l'ASCII). Lève `MasquageError` si une valeur secrète subsiste après masquage."""
    corps = body.decode("utf-8", errors="backslashreplace")
    query_m, corps_m = masquer(query), masquer_corps(corps)
    donnees = _json(corps_m)
    reste = _reste_un_secret(corps_m) if donnees is None else _reste_un_secret_json(donnees)
    if _reste_un_secret(query_m) or reste:
        raise MasquageError("une valeur secrète subsiste après masquage")
    received_at = horodatage(recu_le)
    return Enregistrement(
        id=identifiant(station_id, method, path, query_m, corps_m, received_at),
        hash_version=HASH_VERSION,
        station_id=station_id,
        received_at=received_at,
        clock_synced=clock_synced,
        monotonic_ns=monotonic_ns,
        boot_id=boot_id,
        method=method,
        path=path,
        query=query_m,
        body=corps_m,
    )
