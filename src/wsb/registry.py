"""Registre des fournisseurs (config/providers.yaml), validé contre config/variables.yaml.

Une source comparée est un couple (fournisseur, modèle), identifiée « fournisseur/modèle ».
Les variables du fournisseur sont héritées par chaque modèle, qui peut les remplacer une à une.
Les noms de champs suivent les clés du YAML (en français).
"""

from collections.abc import Iterator
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    Strict,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from wsb.units import convert

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
PROVIDERS_PATH = CONFIG_DIR / "providers.yaml"
VARIABLES_PATH = CONFIG_DIR / "variables.yaml"

# Vocabulaire documenté en bas de config/variables.yaml.
Semantique = Literal[
    "instant",
    "somme_heure_precedente",
    "somme_heure_suivante",
    "somme_3h_precedentes",
    "max_heure_precedente",
    "cumul_depuis_debut_du_run",
    "inconnue",
]
Statut = Literal["confirme", "a_confirmer"]
Droit = Literal["autorisee", "limitee", "interdite", "non_documente"]
Slug = Annotated[str, Field(pattern=r"^[a-z0-9]+(?:[-_][a-z0-9]+)*$")]
# Strict : un `no` YAML non cité deviendrait False, puis 0 en mode lax.
Parametres = dict[str, StrictStr | StrictInt]
Positif = Annotated[int, Field(gt=0)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Cle(_Strict):
    """Nom de la variable d'environnement (jamais la valeur) et paramètre d'URL à masquer."""

    variable_env: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]*$")]
    parametre: Annotated[str, Field(min_length=1)]


class Quota(_Strict):
    par_minute: Positif | None = None
    par_heure: Positif | None = None
    par_jour: Positif | None = None
    par_mois: Positif | None = None


class Licence(_Strict):
    nom: str
    url: HttpUrl
    attribution: str
    stockage: Droit
    redistribution: Droit
    # Conditions d'utilisation : usage commercial et jour UTC de la lecture (date seule, ni
    # datetime ni chaîne : PyYAML lit `2026-12-04` en date).
    usage_commercial: Droit | None = None
    consulte_le: Annotated[date, Strict()] | None = None
    note: str | None = None


class VariableServie(_Strict):
    champ: str | Annotated[list[str], Field(min_length=2)]
    unite_source: str
    semantique: Semantique
    statut: Statut
    # En deçà, la couche n'est pas servie : ne pas la demander.
    echeance_min_h: Positif | None = None
    # Au-delà, la sémantique ne tient plus : la variable n'est pas comparée.
    echeance_max_h: Positif | None = None
    note: str | None = None


class SegmentPas(_Strict):
    jusqu_a_h: Positif
    pas_h: Positif


class Modele(_Strict):
    nom: str
    modele_sous_jacent: Slug | None
    parametres: Parametres = {}
    runs_utc: list[Annotated[int, Field(ge=0, le=23)]] | None
    pas: Annotated[list[SegmentPas], Field(min_length=1)]
    cadence_snapshot_h: Positif
    delai_publication_h: Annotated[StrictInt, Field(gt=0)] | None = None
    echeances_par_cycle_h: dict[
        Annotated[StrictInt, Field(ge=0, le=23)], Annotated[StrictInt, Field(gt=0)]
    ] = {}
    variables: dict[str, VariableServie] = {}

    @field_validator("runs_utc")
    @classmethod
    def _runs_tries(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and (not v or v != sorted(set(v))):
            raise ValueError("runs_utc doit être non vide, trié et sans doublon")
        return v

    @field_validator("pas")
    @classmethod
    def _pas_coherents(cls, v: list[SegmentPas]) -> list[SegmentPas]:
        debut = 0
        for seg in v:
            if seg.jusqu_a_h <= debut or (seg.jusqu_a_h - debut) % seg.pas_h:
                raise ValueError(f"segment de pas incohérent après {debut} h : {seg}")
            debut = seg.jusqu_a_h
        return v

    @model_validator(mode="after")
    def _cadence_vs_runs(self) -> Self:
        # Planification (#65) : une grille horaire identique chaque jour UTC.
        if 24 % self.cadence_snapshot_h and self.cadence_snapshot_h % 24:
            raise ValueError(f"cadence {self.cadence_snapshot_h} h : diviseur ou multiple de 24")
        # Collecter plus souvent que les runs ne produit que des doublons.
        if self.runs_utc is not None:
            cycle = [*self.runs_utc, self.runs_utc[0] + 24]
            ecart = min(b - a for a, b in pairwise(cycle))
            if self.cadence_snapshot_h < ecart:
                raise ValueError(
                    f"cadence {self.cadence_snapshot_h} h < écart entre runs {ecart} h"
                )
        for hour, horizon in self.echeances_par_cycle_h.items():
            if hour not in (self.runs_utc or []) or horizon > self.echeance_max_h:
                raise ValueError("échéance par cycle hors runs déclarés ou horizon du modèle")
        return self

    @property
    def echeance_max_h(self) -> int:
        return self.pas[-1].jusqu_a_h


class Fournisseur(_Strict):
    nom: str
    url_base: HttpUrl
    cle: Cle | None
    quota: Quota
    licence: Licence
    source_heure_run: Literal["reponse", "meta_json", "parametre_requete", "aucune"]
    fiche: str
    note: str | None = None
    parametres: Parametres = {}
    variables: dict[str, VariableServie] = {}
    catalogue_variables: dict[str, VariableServie] = {}
    modeles: Annotated[dict[Slug, Modele], Field(min_length=1)]

    @model_validator(mode="after")
    def _publication_open_meteo(self) -> Self:
        if self.url_base.host == "single-runs-api.open-meteo.com" and any(
            m.delai_publication_h is None for m in self.modeles.values()
        ):
            raise ValueError("Open-Meteo exige un délai de publication par modèle")
        return self

    @field_validator("url_base")
    @classmethod
    def _https(cls, v: HttpUrl) -> HttpUrl:
        if v.scheme != "https":
            raise ValueError("url_base doit être en HTTPS")
        # La clé passe par `cle.parametre`, jamais dans l'URL versionnée.
        if v.query or v.fragment or v.username or v.password:
            raise ValueError("url_base sans requête, fragment ni identifiants")
        return v


class Source(_Strict):
    """Couple (fournisseur, modèle) avec ses variables et paramètres effectifs."""

    id: str
    fournisseur_id: str
    modele_id: str
    fournisseur: Fournisseur
    modele: Modele
    variables: dict[str, VariableServie]
    parametres: Parametres

    @property
    def variables_connues(self) -> dict[str, VariableServie]:
        """Catalogue historique, avec les sémantiques propres au modèle."""
        return {**self.fournisseur.catalogue_variables, **self.modele.variables, **self.variables}


class Registre(_Strict):
    version: Literal[1]
    fournisseurs: Annotated[dict[Slug, Fournisseur], Field(min_length=1)]

    def sources(self) -> Iterator[Source]:
        for f_id, f in self.fournisseurs.items():
            for m_id, m in f.modeles.items():
                yield Source(
                    id=f"{f_id}/{m_id}",
                    fournisseur_id=f_id,
                    modele_id=m_id,
                    fournisseur=f,
                    modele=m,
                    variables={**f.variables, **m.variables},
                    parametres={**f.parametres, **m.parametres},
                )

    def source(self, source_id: str) -> Source:
        for s in self.sources():
            if s.id == source_id:
                return s
        raise KeyError(source_id)

    def check_variables(self, canonical_units: dict[str, str]) -> Self:
        """Vérifie codes connus et unite_source convertible vers l'unité canonique."""
        for s in self.sources():
            if not s.variables:
                raise ValueError(f"{s.id} : aucune variable servie")
            for code, v in s.variables_connues.items():
                if code not in canonical_units:
                    raise ValueError(f"{s.id} : variable inconnue {code!r}")
                try:
                    convert(0.0, v.unite_source, canonical_units[code])
                except ValueError as e:
                    raise ValueError(f"{s.id}.{code} : {e}") from None
                if v.echeance_max_h is not None and v.echeance_max_h > s.modele.echeance_max_h:
                    raise ValueError(
                        f"{s.id}.{code} : echeance_max_h {v.echeance_max_h} h > "
                        f"échéance du modèle {s.modele.echeance_max_h} h"
                    )
        return self


class _VariableCanonique(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    code: str
    unite: str


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader qui refuse les clés en double (sinon la dernière écrase la première)."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        # Contrôle sur les clés écrites, avant `flatten_mapping` : une clé explicite peut
        # légitimement remplacer une clé héritée par `<<: *ancre`.
        seen: set[Any] = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=deep)
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"clé en double : {key!r}", key_node.start_mark
                )
            seen.add(key)
        self.flatten_mapping(node)
        return super().construct_mapping(node, deep=deep)


def _read_yaml(path: Path) -> Any:
    return yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)


class _Variables(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    variables: Annotated[list[_VariableCanonique], Field(min_length=1)]


def load_canonical_units(path: Path = VARIABLES_PATH) -> dict[str, str]:
    """Code canonique → unité canonique, depuis config/variables.yaml."""
    try:
        variables = _Variables.model_validate(_read_yaml(path)).variables
    except ValidationError as e:
        raise ValueError(f"{path} mal formé : {e}") from None
    units: dict[str, str] = {}
    for v in variables:
        if v.code in units:
            raise ValueError(f"{path} : code canonique en double {v.code!r}")
        units[v.code] = v.unite
    return units


def load_registry(path: Path = PROVIDERS_PATH, variables_path: Path = VARIABLES_PATH) -> Registre:
    """Charge et valide le registre, y compris contre les variables canoniques."""
    data = _read_yaml(path)
    return Registre.model_validate(data).check_variables(load_canonical_units(variables_path))
