"""Les tableaux de bord Grafana versionnés doivent rester sûrs et cohérents."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from wsb.pipeline.qc import FLAGS_INFORMATIFS

DOSSIER = Path(__file__).resolve().parents[1] / "deploy/vps/grafana/dashboards"
FICHIERS = sorted(DOSSIER.rglob("*.json"))
IDS = [str(f.relative_to(DOSSIER).as_posix()) for f in FICHIERS]

DATASOURCE_UID = "wsb-postgres"
DATASOURCE_TYPE = "grafana-postgresql-datasource"
UID_GRAFANA = "-- Grafana --"

# Identifiant après FROM/JOIN (hors sous-requête « FROM ( »).
RE_SOURCE = re.compile(r"\b(?:from|join)\s+(?!\()([^\s,;)]+)", re.IGNORECASE)
# Jointure implicite « FROM a [alias], b » : la 2e table échapperait au contrôle.
RE_VIRGULE = re.compile(
    r"\b(?:from|join)\s+(?!\()[^\s,;()]+(?:\s+(?:as\s+)?\w+)?\s*,", re.IGNORECASE
)
# Retirés avant analyse : commentaires (d'abord : une apostrophe « l'heure » fausserait les
# littéraux), littéraux, et FROM qui ne désignent pas une table.
RE_NEUTRES = re.compile(
    r"--[^\n]*|/\*.*?\*/"
    r"|'[^']*'"
    r"|\b(?:extract|substring|trim|overlay|position)\s*\([^)]*\)"
    r"|\bis\s+(?:not\s+)?distinct\s+from\b",
    re.IGNORECASE | re.DOTALL,
)
# Variables de dashboard : $nom, ${nom} ou ${nom:format} ; les macros $__ sont exclues.
RE_VARIABLE = re.compile(r"\$\{?(?!__)([A-Za-z]\w*)")
# Liste des flags QC tolérés dans le tableau « Séries » : `qc_flags <@ ARRAY[...]`.
RE_FLAGS_INFORMATIFS = re.compile(r"qc_flags\s*<@\s*ARRAY\[([^\]]*)\]", re.IGNORECASE)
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


def panneaux(doc: Any) -> Iterator[dict[str, Any]]:
    """Panneaux, y compris ceux imbriqués dans des lignes (`row`)."""
    pile = list(doc.get("panels", []))
    while pile:
        panneau = pile.pop()
        pile.extend(panneau.get("panels", []))
        yield panneau


def requetes_cibles(doc: Any) -> Iterator[tuple[str, dict[str, Any]]]:
    """(contexte, requête) de chaque panneau, annotation non intégrée et variable query."""
    for panneau in panneaux(doc):
        if panneau.get("type") in ("row", "text"):
            continue
        cibles = panneau.get("targets")
        assert cibles, f"panneau sans requête : {panneau.get('title')}"
        for cible in cibles:
            yield f"panneau {panneau.get('title')!r}", cible
    for annotation in doc.get("annotations", {}).get("list", []):
        if annotation.get("builtIn") != 1:
            yield f"annotation {annotation.get('name')!r}", annotation
    for variable in doc.get("templating", {}).get("list", []):
        if variable.get("type") == "query":
            yield f"variable {variable.get('name')!r}", variable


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
            continue  # annotation intégrée de Grafana, la seule tolérée (voir ci-dessous)
        assert valeur.get("uid") == DATASOURCE_UID
        assert valeur.get("type") == DATASOURCE_TYPE


@pytest.mark.parametrize("chemin", FICHIERS, ids=IDS)
def test_requetes_qualifiees_schema_grafana(chemin: Path) -> None:
    sqls = requetes_sql(charger(chemin))
    assert sqls, "aucune requête SQL trouvée"
    for sql in sqls:
        assert not RE_INTERDIT.search(sql), f"schéma interdit : {sql}"
        analysable = RE_NEUTRES.sub(" ", sql)
        assert not RE_VIRGULE.search(analysable), f"jointure par virgule interdite : {sql}"
        sources = RE_SOURCE.findall(analysable)
        assert sources, f"aucune table lue : {sql}"
        for source in sources:
            assert source.lower().startswith("grafana."), f"non qualifié ({source}) : {sql}"


@pytest.mark.parametrize("chemin", FICHIERS, ids=IDS)
def test_chaque_requete_explicite(chemin: Path) -> None:
    """Pas de datasource héritée ni de requête en mode builder : tout passe par les contrôles."""
    doc = charger(chemin)
    for contexte, requete in requetes_cibles(doc):
        source = requete.get("datasource")
        assert isinstance(source, dict), f"{contexte} : datasource absente"
        assert source.get("uid") == DATASOURCE_UID, f"{contexte} : datasource {source!r}"
        if contexte.startswith("variable"):
            sql = requete.get("query")
        else:
            cible = requete.get("target", requete)  # annotation : requête sous `target`
            sql = cible.get("rawSql")
            assert cible.get("rawQuery") is True, f"{contexte} : mode builder"
            assert cible.get("editorMode") == "code", f"{contexte} : mode builder"
        assert isinstance(sql, str) and sql.strip(), f"{contexte} : SQL brut absent"
    for annotation in doc.get("annotations", {}).get("list", []):
        if annotation.get("datasource", {}).get("uid") == UID_GRAFANA:
            assert annotation.get("builtIn") == 1, "datasource Grafana hors annotation intégrée"


@pytest.mark.parametrize("chemin", FICHIERS, ids=IDS)
def test_variables_declarees(chemin: Path) -> None:
    doc = charger(chemin)
    declarees = {v["name"] for v in doc.get("templating", {}).get("list", [])}
    texte = json.dumps(doc, ensure_ascii=False)
    utilisees = set(RE_VARIABLE.findall(texte))
    assert utilisees <= declarees, f"variables non déclarées : {sorted(utilisees - declarees)}"


def test_flags_qc_informatifs_alignes_sur_le_pipeline() -> None:
    """« Séries » sépare les relevés QC comme `appariement._qc_ok` (flags initiaux)."""
    sqls = requetes_sql(charger(DOSSIER / "series.json"))
    listes = {
        frozenset(re.findall(r"'([^']+)'", liste))
        for sql in sqls
        for liste in RE_FLAGS_INFORMATIFS.findall(sql)
    }
    assert listes == {FLAGS_INFORMATIFS}
    signalees = [s for s in sqls if re.search(r"NOT\s*\(\s*qc_flags\s*<@", s, re.IGNORECASE)]
    valides = [s for s in sqls if RE_FLAGS_INFORMATIFS.search(s) and s not in signalees]
    assert len(signalees) == 1 and len(valides) == 1, "attendu : une série valide, une signalée"
