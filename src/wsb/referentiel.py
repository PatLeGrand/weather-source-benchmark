"""Chargement et validation du référentiel lent depuis `config/` (#38).

- `variables.yaml` (#29) : variables canoniques ;
- `providers.yaml` (#28) : fournisseurs, modèles et sources, via `wsb.registry` ;
- `zones.yaml` : zones géographiques ;
- `stations/<id>.yaml` (#23) : une station, son emplacement et ses capteurs ;
- `planchers.yaml` (#168) : composantes du plancher d'incertitude par variable ;
- `voisines.yaml` (#169) : stations officielles voisines des stations locales.

Une station a un seul emplacement, qui porte son identifiant (location `code` = station `id`).
Les fichiers zones, stations et voisines sont optionnels : leur absence donne un référentiel
sans zone, station ni voisine.
"""

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from wsb.registry import (
    CONFIG_DIR,
    Registre,
    Slug,
    _read_yaml,
    _Strict,
    load_registry,
)


class Plage(_Strict):
    min: float
    max: float

    @model_validator(mode="after")
    def _ordonnee(self) -> "Plage":
        if self.min >= self.max:
            raise ValueError(f"plage vide : {self.min} ≥ {self.max}")
        return self


class VariableCanonique(BaseModel):
    """Champs de config/variables.yaml repris en base ; le reste (règles station) est ignoré."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    code: Slug
    nom: str
    unite: str
    aggregation_type: Literal["instant", "mean", "max", "sum"]
    appariement: Literal["valid_time", "fenetre"]
    fenetre: str | None = None
    circulaire: bool = False
    plage_valide: Plage

    @property
    def fenetre_min(self) -> int | None:
        if self.fenetre is None:
            return None
        m = re.fullmatch(r"([1-9][0-9]*)(min|h)", self.fenetre)
        if m is None:
            raise ValueError(f"{self.code} : fenetre illisible {self.fenetre!r} (ex. 10min, 1h)")
        n = int(m.group(1))
        return n * 60 if m.group(2) == "h" else n

    @model_validator(mode="after")
    def _fenetre_coherente(self) -> "VariableCanonique":
        _ = self.fenetre_min
        if self.appariement == "fenetre" and self.fenetre is None:
            raise ValueError(f"{self.code} : appariement par fenêtre sans `fenetre`")
        if self.aggregation_type != "instant" and self.fenetre is None:
            raise ValueError(f"{self.code} : agrégation {self.aggregation_type} sans `fenetre`")
        return self


class _FichierVariables(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    version: Literal[1]
    variables: Annotated[list[VariableCanonique], Field(min_length=1)]


class Zone(_Strict):
    nom: str
    type: Literal["ville", "bassin", "region"]
    perimetre: dict[str, object] | None = None  # GeoJSON, non exploité au MVP


class _FichierZones(_Strict):
    version: Literal[1]
    zones: dict[Slug, Zone] = Field(default_factory=dict)


class Emplacement(_Strict):
    lat: Annotated[float, Field(ge=-90, le=90)]
    lon: Annotated[float, Field(ge=-180, le=180)]
    altitude_m: float | None = None


class Capteur(_Strict):
    # Précision constructeur (±), exprimée dans l'unité CANONIQUE de la variable : une
    # précision est un écart, convertir °F → °C par la formule des températures serait faux.
    precision: Annotated[float, Field(gt=0)] | None = None
    hauteur_m: Annotated[float, Field(ge=0)] | None = None
    abri: Literal["ventile", "non_ventile", "aucun"] | None = None
    note: str | None = None


class Station(_Strict):
    version: Literal[1]
    id: Slug
    nom: str
    zone: Slug
    marque: str
    modele: str
    emplacement: Emplacement
    classe_omm: Annotated[int, Field(ge=1, le=5)] | None = None
    mise_en_service: date | None = None  # date UTC
    fuseau_console: str | None = None  # IANA, ex. America/Toronto
    serveur_ntp: str | None = None
    notes_site: str | None = None
    # Clé = code de variable canonique.
    capteurs: dict[Slug, Capteur] = Field(default_factory=dict)

    @field_validator("fuseau_console")
    @classmethod
    def _fuseau_iana(cls, v: str | None) -> str | None:
        if v is not None:
            try:
                ZoneInfo(v)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError(f"fuseau IANA inconnu : {v!r}") from None
        return v


class PlancherVariable(_Strict):
    """Composantes du plancher d'incertitude d'une variable, dans son unité canonique."""

    capteur: Annotated[float, Field(ge=0, allow_inf_nan=False)]  # défaut sans précision connue
    representativite: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    justification: Annotated[str, Field(min_length=1)]


class _FichierPlanchers(_Strict):
    version: Literal[1]
    planchers: dict[Slug, PlancherVariable] = Field(default_factory=dict)


class Voisine(_Strict):
    """Station officielle d'un réseau externe, voisine d'une ou plusieurs stations locales."""

    id: Slug
    nom: str
    reseau: Literal["eccc"]
    identifiant: Annotated[str, Field(min_length=1)]  # ECCC : CLIMATE_IDENTIFIER
    emplacement: Emplacement
    # Clé = code de station locale ; valeur = distance orthodromique en km.
    voisine_de: dict[Slug, Annotated[float, Field(gt=0, allow_inf_nan=False)]]


class _FichierVoisines(_Strict):
    version: Literal[1]
    voisines: list[Voisine] = Field(default_factory=list)


@dataclass(frozen=True)
class Referentiel:
    variables: list[VariableCanonique]
    registre: Registre
    zones: dict[str, Zone]
    stations: list[Station]
    planchers: dict[str, PlancherVariable] = field(default_factory=dict)
    voisines: list[Voisine] = field(default_factory=list)


def _valider[M: BaseModel](path: Path, model: type[M]) -> M:
    try:
        return model.model_validate(_read_yaml(path))
    except ValidationError as e:
        raise ValueError(f"{path} mal formé : {e}") from None


def load_referentiel(config_dir: Path = CONFIG_DIR) -> Referentiel:
    """Charge tout `config_dir` et vérifie les références croisées."""
    fv = _valider(config_dir / "variables.yaml", _FichierVariables)
    codes = [v.code for v in fv.variables]
    if len(set(codes)) != len(codes):
        raise ValueError(f"{config_dir / 'variables.yaml'} : code de variable en double")

    registre = load_registry(config_dir / "providers.yaml", config_dir / "variables.yaml")

    zones: dict[str, Zone] = {}
    zones_path = config_dir / "zones.yaml"
    if zones_path.exists():
        fz = _valider(zones_path, _FichierZones)
        zones = dict(fz.zones)

    stations: list[Station] = []
    for path in sorted((config_dir / "stations").glob("*.yaml")):
        st = _valider(path, Station)
        if st.id != path.stem:
            raise ValueError(f"{path} : id {st.id!r} différent du nom de fichier")
        if st.zone not in zones:
            raise ValueError(f"{path} : zone inconnue {st.zone!r} (absente de zones.yaml)")
        inconnues = sorted(set(st.capteurs) - set(codes))
        if inconnues:
            raise ValueError(f"{path} : capteurs de variables inconnues {inconnues}")
        stations.append(st)

    planchers: dict[str, PlancherVariable] = {}
    planchers_path = config_dir / "planchers.yaml"
    if planchers_path.exists():
        fp = _valider(planchers_path, _FichierPlanchers)
        inconnues = sorted(set(fp.planchers) - set(codes))
        if inconnues:
            raise ValueError(f"{planchers_path} : variables inconnues {inconnues}")
        planchers = dict(fp.planchers)

    voisines: list[Voisine] = []
    voisines_path = config_dir / "voisines.yaml"
    if voisines_path.exists():
        voisines = list(_valider(voisines_path, _FichierVoisines).voisines)
        ids = [v.id for v in voisines]
        if len(set(ids)) != len(ids):
            raise ValueError(f"{voisines_path} : id de voisine en double")
        reseaux = [(v.reseau, v.identifiant) for v in voisines]
        if len(set(reseaux)) != len(reseaux):
            raise ValueError(f"{voisines_path} : identifiant de réseau en double")
        codes_stations = {s.id for s in stations}
        for v in voisines:
            inconnues = sorted(set(v.voisine_de) - codes_stations)
            if inconnues:
                raise ValueError(
                    f"{voisines_path} : {v.id} voisine de stations inconnues {inconnues}"
                )

    return Referentiel(
        variables=list(fv.variables),
        registre=registre,
        zones=zones,
        stations=stations,
        planchers=planchers,
        voisines=voisines,
    )
