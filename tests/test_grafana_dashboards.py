"""Les tableaux de bord Grafana versionnés doivent rester sûrs et cohérents."""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from wsb.pipeline.qc import FLAGS_INFORMATIFS
from wsb.schema import FENETRES, IC_METRIQUES, LEAD_BINS, STRATE_TYPES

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


@pytest.mark.parametrize("chemin", FICHIERS, ids=IDS)
def test_variables_multiples_tolerent_la_liste_vide(chemin: Path) -> None:
    """Une variable multiple sans valeur (base vide) ne doit pas produire `IN ()`.

    `= ANY(ARRAY[...]::text[])` reste valide sur une liste vide et ne renvoie aucune ligne.
    """
    doc = charger(chemin)
    multiples = {
        v["name"] for v in doc["templating"]["list"] if v.get("multi") or v.get("includeAll")
    }
    for p in panneaux(doc):
        for c in p.get("targets", []):
            sql = c.get("rawSql", "")
            for nom in multiples:
                usages = re.findall(rf"(.{{0,7}})\$\{{{nom}(?::\w+)?\}}(.{{0,9}})", sql)
                for avant, apres in usages:
                    assert avant.endswith("ARRAY[") and apres.startswith("]::text[]"), (
                        f"{chemin.name} : ${nom} hors de ANY(ARRAY[...]::text[])"
                    )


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


# --- « Métriques » (#160) : afficher la vue `grafana.metriques`, sans classer ni calculer. ---

METRIQUES = DOSSIER / "metriques.json"
SERIES = DOSSIER / "series.json"


def test_series_lieu_deduit_de_la_station() -> None:
    """Le lieu des prévisions est celui de la station choisie (#189), pas un choix libre."""
    (lieu,) = [v for v in charger(SERIES)["templating"]["list"] if v["name"] == "lieu"]
    requete = lieu["query"]
    assert "FROM grafana.observations" in requete
    # Valeur échappée par Grafana (`:sqlstring`) : jamais interpolée brute.
    assert re.search(r"WHERE station = \$\{station:sqlstring\}", requete), requete


# Colonnes de score de la vue : seules à pouvoir être vides (`insufficient_data`).
COLONNES_SCORES = tuple(
    f"{m}{suffixe}" for m in IC_METRIQUES for suffixe in ("", "_ci_low", "_ci_high")
)
RE_ORDER_BY = re.compile(r"\border\s+by\b(.*)$", re.IGNORECASE | re.DOTALL)
RE_CALCUL = re.compile(
    r"\b(?:avg|sum|min|max|sqrt|abs|power|stddev\w*|variance|percentile\w*|rank|dense_rank"
    r"|row_number|ntile|greatest|least)\s*\(",
    re.IGNORECASE,
)


def table_metriques(doc: Any) -> tuple[dict[str, Any], str]:
    """Le panneau qui lit `grafana.metriques` (un seul attendu) et son SQL."""
    trouves = [
        (p, c["rawSql"])
        for p in panneaux(doc)
        for c in p.get("targets", [])
        if "grafana.metriques" in c.get("rawSql", "")
    ]
    assert len(trouves) == 1, "attendu : un seul panneau de métriques"
    return trouves[0]


def options_custom(doc: Any, nom: str) -> list[str]:
    (variable,) = [v for v in doc["templating"]["list"] if v["name"] == nom]
    assert variable["type"] == "custom"
    valeurs = [o["value"] for o in variable["options"]]
    assert variable["query"].split(",") == valeurs
    return valeurs


def test_metriques_filtres_alignes_sur_le_schema() -> None:
    doc = charger(METRIQUES)
    assert options_custom(doc, "horizon") == list(LEAD_BINS)
    assert options_custom(doc, "strate_type") == list(STRATE_TYPES)
    # Les agrégats journaliers n'ont jamais d'IC (`sans_ic`) : pas de fenêtre `jour`.
    assert options_custom(doc, "fenetre") == [f for f in FENETRES if f != "jour"]
    _, sql = table_metriques(doc)
    ordre = re.search(r"array_position\(ARRAY\[([^\]]*)\]", sql)
    assert ordre is not None
    assert re.findall(r"'([^']+)'", ordre.group(1)) == list(LEAD_BINS)


def test_metriques_aucun_classement() -> None:
    """Ordre fixe (horizon, strate, source) : jamais trié sur un score, un IC ou N."""
    panneau, sql = table_metriques(charger(METRIQUES))
    ordre = RE_ORDER_BY.search(sql)
    assert ordre is not None, "ordre d'affichage non fixé"
    colonnes = set(re.findall(r"\b[a-z_]+\b", RE_NEUTRES.sub(" ", ordre.group(1)).lower()))
    assert colonnes <= {"array_position", "array", "lead_bin", "strate", "source"}, colonnes
    assert not panneau.get("options", {}).get("sortBy"), "tri initial sur une colonne"
    assert not panneau.get("transformations"), "transformation (tri, calcul) interdite"


def test_metriques_aucun_calcul() -> None:
    """Les scores et leurs IC sont lus tels quels dans la vue, jamais recalculés."""
    _, sql = table_metriques(charger(METRIQUES))
    assert not RE_CALCUL.search(sql), f"calcul dans Grafana : {sql}"
    for colonne in COLONNES_SCORES:
        assert re.search(rf'\b{colonne} AS "', sql), f"{colonne} absente ou transformée"


def test_metriques_insufficient_data_et_effectif_visibles() -> None:
    panneau, sql = table_metriques(charger(METRIQUES))
    assert re.search(r'\bn AS "', sql) and re.search(r"\bstatut\b", sql)
    alias = dict(re.findall(r'\b(\w+) AS "([^"]+)"', sql))
    vides = [
        re.compile(o["matcher"]["options"].strip("/"))
        for o in panneau["fieldConfig"]["overrides"]
        if o["matcher"]["id"] == "byRegexp"
        and {"id": "noValue", "value": "insufficient_data"} in o["properties"]
    ]
    assert vides, "aucune cellule vide affichée comme insufficient_data"
    for colonne in COLONNES_SCORES:
        assert any(r.search(alias[colonne]) for r in vides), f"{colonne} : vide non signalé"


# --- « Complétude » (#180) : la vue `grafana.completude`, seuil MVP de 98 %. ---

COMPLETUDE = DOSSIER / "completude.json"
SEUIL_MVP = 98


def sql_completude(doc: Any, format_: str) -> str:
    (sql,) = [
        c["rawSql"]
        for p in panneaux(doc)
        for c in p.get("targets", [])
        if c.get("format") == format_
    ]
    return str(sql)


def test_completude_lit_la_vue_seule() -> None:
    for sql in requetes_sql(charger(COMPLETUDE)):
        sources = RE_SOURCE.findall(RE_NEUTRES.sub(" ", sql))
        assert {s.lower() for s in sources} == {"grafana.completude"}, sql


def test_completude_seuil_98_sur_chaque_panneau() -> None:
    for panneau in panneaux(charger(COMPLETUDE)):
        config = panneau["fieldConfig"]
        blocs = [config["defaults"]] + [
            {p["id"]: p["value"] for p in o["properties"]} for o in config["overrides"]
        ]
        # Seuils des pourcentages ; les colonnes « Jours sur N » ont leur propre seuil (N).
        seuils = [
            b["thresholds"]["steps"]
            for b in blocs
            if "thresholds" in b and b.get("unit") == "percent"
        ]
        assert seuils, f"{panneau['title']} : aucun seuil"
        for etapes in seuils:
            assert [e["value"] for e in etapes] == [None, SEUIL_MVP]
            assert [e["color"] for e in etapes] == ["red", "green"]
        assert f"{SEUIL_MVP} %" in panneau["title"]


def test_completude_ordre_fixe_sans_classement() -> None:
    sql = sql_completude(charger(COMPLETUDE), "table")
    ordre = RE_ORDER_BY.search(sql)
    assert ordre is not None
    colonnes = set(re.findall(r"\b[a-z_]+\b", ordre.group(1).lower()))
    assert colonnes <= {"c", "type", "desc", "source", "lieu", "nulls", "first"}, colonnes


@pytest.mark.db
def test_completude_fenetres_7_et_30_jours_utc(conn: Any) -> None:
    """Exécutée sous `wsb_lecture` : 7 et 30 dernières journées closes, jour courant exclu."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import insert, text

    from wsb.schema import completude_journaliere

    aujourdhui = datetime.now(UTC).date()
    conn.execute(text("DELETE FROM completude_journaliere"))  # transaction annulée en fin de test
    lignes = [
        {"jour": aujourdhui - timedelta(days=k), "pourcentage": 50.0 if k == 3 else 100.0}
        for k in range(1, 32)
    ] + [{"jour": aujourdhui, "pourcentage": 0.0}]
    conn.execute(
        insert(completude_journaliere),
        [
            {**ligne, "type": "station", "source": "wu-pws/x", "recus": 1, "attendus": 288}
            for ligne in lignes
        ],
    )
    conn.execute(text("CREATE ROLE wsb_test_completude NOLOGIN IN ROLE wsb_lecture"))
    conn.execute(text("SET LOCAL ROLE wsb_test_completude"))
    (ligne,) = conn.execute(text(sql_completude(charger(COMPLETUDE), "table"))).mappings()
    assert ligne["7 j (%)"] == pytest.approx((6 * 100 + 50) / 7)
    assert ligne["Jours sur 7"] == 7
    assert ligne["30 j (%)"] == pytest.approx((29 * 100 + 50) / 30)
    assert ligne["Jours sur 30"] == 30
    assert ligne["Pire jour sur 30 (%)"] == 50
