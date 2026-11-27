"""Les tableaux de bord Grafana versionnés doivent rester sûrs et cohérents."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

DOSSIER = Path(__file__).resolve().parents[1] / "deploy/vps/grafana/dashboards"
FICHIERS = sorted(DOSSIER.rglob("*.json"))
IDS = [str(f.relative_to(DOSSIER).as_posix()) for f in FICHIERS]

DATASOURCE_UID = "wsb-postgres"
DATASOURCE_TYPE = "grafana-postgresql-datasource"
UID_GRAFANA = "-- Grafana --"

# Identifiant après FROM/JOIN (hors sous-requête « FROM ( »).
RE_SOURCE = re.compile(r"\b(?:from|join)\s+(?!\()([^\s,;)]+)", re.IGNORECASE)
RE_EXTRACT = re.compile(r"\bextract\s*\([^)]*\)", re.IGNORECASE)
RE_INTERDIT = re.compile(r"\bpublic\.|pg_catalog|information_schema", re.IGNORECASE)


def charger(chemin: Path) -> Any:
    return json.loads(chemin.read_text(encoding="utf-8"))


def parcourir(noeud: Any) -> Iterator[tuple[str, Any]]:
    """Produit toutes les paires (clé, valeur) du document, récursivement."""
    if isinstance(noeud, dict):
        for cle, valeur in noeud.items():
            yield str(cle), valeur
            yield from parcourir(valeur)
    elif isinstance(noeud, list):
        for element in noeud:
            yield from parcourir(element)


def requetes_sql(doc: Any) -> list[str]:
    """Tous les rawSql, plus query/definition des variables de type query."""
    sqls = [v for k, v in parcourir(doc) if k == "rawSql" and isinstance(v, str)]
    for variable in doc.get("templating", {}).get("list", []):
        if variable.get("type") == "query":
            for cle in ("query", "definition"):
                valeur = variable.get(cle)
                if isinstance(valeur, str):
                    sqls.append(valeur)
    return sqls


def test_au_moins_un_dashboard() -> None:
    assert FICHIERS, f"aucun dashboard JSON dans {DOSSIER}"


def test_uids_uniques() -> None:
    uids = [charger(f)["uid"] for f in FICHIERS]
    assert len(uids) == len(set(uids))


@pytest.mark.parametrize("chemin", FICHIERS, ids=IDS)
def test_structure_de_base(chemin: Path) -> None:
    doc = charger(chemin)
    assert isinstance(doc, dict)
    assert isinstance(doc.get("uid"), str) and doc["uid"].strip()
    assert isinstance(doc.get("title"), str) and doc["title"].strip()
    assert doc.get("timezone") == "utc"
    assert doc.get("editable") is False


@pytest.mark.parametrize("chemin", FICHIERS, ids=IDS)
def test_datasources_autorisees(chemin: Path) -> None:
    doc = charger(chemin)
    for cle, valeur in parcourir(doc):
        if cle != "datasource":
            continue
        assert isinstance(valeur, dict), f"datasource non structurée : {valeur!r}"
        if valeur.get("uid") == UID_GRAFANA:
            continue
        assert valeur.get("uid") == DATASOURCE_UID
        assert valeur.get("type") == DATASOURCE_TYPE


@pytest.mark.parametrize("chemin", FICHIERS, ids=IDS)
def test_requetes_qualifiees_schema_grafana(chemin: Path) -> None:
    sqls = requetes_sql(charger(chemin))
    assert sqls, "aucune requête SQL trouvée"
    for sql in sqls:
        assert not RE_INTERDIT.search(sql), f"schéma interdit : {sql}"
        sources = RE_SOURCE.findall(RE_EXTRACT.sub("", sql))
        assert sources, f"aucune table lue : {sql}"
        for source in sources:
            assert source.lower().startswith("grafana."), f"non qualifié ({source}) : {sql}"
