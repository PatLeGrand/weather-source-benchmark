"""Schéma PostgreSQL (SQLAlchemy Core). Les migrations Alembic en sont la trace figée.

Référentiel (#38) : tables lentes, chargées depuis `config/` par `wsb seed`. Une ligne qui
disparaît de la config n'est jamais supprimée (des mesures peuvent la référencer) : elle passe
à `active = false`. Chaque table a un `code` stable (clé du YAML) et un `id` technique.
"""

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    Integer,
    MetaData,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.sql.schema import SchemaItem

# Noms de contraintes déterministes : la migration et le modèle restent comparables.
metadata = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)

# Vocabulaire repris tel quel des YAML (pas de traduction, source unique de vérité).
AGGREGATION_TYPES = ("instant", "mean", "max", "sum")
APPARIEMENTS = ("valid_time", "fenetre")
ZONE_TYPES = ("ville", "bassin", "region")
ABRIS = ("ventile", "non_ventile", "aucun")
DROITS = ("autorisee", "limitee", "interdite", "non_documente")
SOURCES_HEURE_RUN = ("reponse", "meta_json", "parametre_requete", "aucune")
RESEAUX_EXTERNES = ("eccc",)

_SLUG = "[a-z0-9]+([-_][a-z0-9]+)*"
# Source d'un payload brut : « fournisseur/modèle » ou « station:<id> ».
SOURCE_RE = f"^({_SLUG}/{_SLUG}|station:{_SLUG})$"


def _in(col: str, values: tuple[str, ...]) -> str:
    return f"{col} IN ({', '.join(repr(v) for v in values)})"


def _id() -> Column[int]:
    return Column("id", SmallInteger, Identity(always=True), primary_key=True)


def _code() -> Column[str]:
    return Column("code", Text, nullable=False, unique=True)


def _active() -> Column[bool]:
    return Column("active", Boolean, nullable=False, server_default=true())


variables = Table(
    "variables",
    metadata,
    _id(),
    _code(),
    Column("name", Text, nullable=False),
    Column("unit", Text, nullable=False),
    Column("aggregation_type", Text, nullable=False),
    Column("window_minutes", Integer),
    Column("pairing", Text, nullable=False),
    Column("circular", Boolean, nullable=False, server_default=false()),
    Column("valid_min", Double, nullable=False),
    Column("valid_max", Double, nullable=False),
    _active(),
    CheckConstraint(_in("aggregation_type", AGGREGATION_TYPES), name="aggregation_type"),
    CheckConstraint(_in("pairing", APPARIEMENTS), name="pairing"),
    CheckConstraint("window_minutes > 0", name="window_minutes"),
    CheckConstraint("valid_min < valid_max", name="valid_range"),
)

zones = Table(
    "zones",
    metadata,
    _id(),
    _code(),
    Column("name", Text, nullable=False),
    Column("kind", Text, nullable=False),
    # none_as_null : None devient SQL NULL, pas le JSON `null`.
    Column("perimeter", JSONB(none_as_null=True)),  # GeoJSON, non exploité au MVP
    _active(),
    CheckConstraint(_in("kind", ZONE_TYPES), name="kind"),
)

locations = Table(
    "locations",
    metadata,
    _id(),
    _code(),
    Column("name", Text, nullable=False),
    Column("lat", Double, nullable=False),
    Column("lon", Double, nullable=False),
    Column("elevation_m", Double),
    Column("zone_id", SmallInteger, ForeignKey("zones.id"), nullable=False),
    _active(),
    CheckConstraint("lat BETWEEN -90 AND 90", name="lat"),
    CheckConstraint("lon BETWEEN -180 AND 180", name="lon"),
)

stations = Table(
    "stations",
    metadata,
    _id(),
    _code(),
    Column("location_id", SmallInteger, ForeignKey("locations.id"), nullable=False),
    Column("brand", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("wmo_site_class", SmallInteger),
    Column("commissioned_on", Date),  # date UTC
    Column("console_timezone", Text),  # IANA ; sert à la remise à zéro de la pluie (#29)
    Column("ntp_server", Text),
    Column("siting_notes", Text),
    _active(),
    CheckConstraint("wmo_site_class BETWEEN 1 AND 5", name="wmo_site_class"),
)

sensors = Table(
    "sensors",
    metadata,
    _id(),
    Column("station_id", SmallInteger, ForeignKey("stations.id"), nullable=False),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    # Précision constructeur, dans l'unité canonique de la variable (base de uncertainty_floor).
    Column("accuracy", Double),
    Column("height_m", Double),
    Column("shelter", Text),
    Column("note", Text),
    _active(),
    UniqueConstraint("station_id", "variable_id"),
    CheckConstraint("accuracy > 0", name="accuracy"),
    CheckConstraint("height_m >= 0", name="height_m"),
    CheckConstraint(_in("shelter", ABRIS), name="shelter"),
)

# Plancher d'incertitude (#168, architecture §9.1) par station et variable, unité canonique.
# Ajout seul (trigger) : une nouvelle valeur est une nouvelle version, valable à partir de
# `valid_from` (UTC) jusqu'à la version suivante ; la première vaut aussi pour le passé.
# `floor = sqrt(sensor_component² + representativeness²)`, vérifié par contrainte.
SOURCES_CAPTEUR = ("constructeur", "defaut")
uncertainty_floors = Table(
    "uncertainty_floors",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("station_id", SmallInteger, ForeignKey("stations.id"), nullable=False),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    Column("valid_from", DateTime(timezone=True), nullable=False),
    Column("floor", Double, nullable=False),
    Column("sensor_component", Double, nullable=False),
    Column("sensor_source", Text, nullable=False),
    Column("representativeness", Double, nullable=False),
    Column("justification", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("station_id", "variable_id", "valid_from"),
    CheckConstraint(
        # PostgreSQL classe NaN au-dessus de +Infinity : `< 'Infinity'` refuse aussi NaN.
        "sensor_component >= 0 AND representativeness >= 0 AND floor >= 0"
        " AND sensor_component < 'Infinity'::float8 AND representativeness < 'Infinity'::float8"
        " AND floor < 'Infinity'::float8",
        name="components",
    ),
    CheckConstraint(
        "abs(floor - sqrt(sensor_component ^ 2 + representativeness ^ 2)) <= 1e-9 * (1 + floor)",
        name="floor",
    ),
    CheckConstraint(_in("sensor_source", SOURCES_CAPTEUR), name="sensor_source"),
    CheckConstraint("justification <> ''", name="justification"),
)

# Décisions humaines (#237) : la surveillance SENSOR_DRIFT repart du jour UTC `depuis` ;
# ajout seul (migration 0022).
rebasages_derive = Table(
    "rebasages_derive",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("station_id", SmallInteger, ForeignKey("stations.id"), nullable=False),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    Column("depuis", Date, nullable=False),
    Column("motif", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    UniqueConstraint("station_id", "variable_id", "depuis"),
    CheckConstraint("motif <> ''", name="motif"),
)

providers = Table(
    "providers",
    metadata,
    _id(),
    _code(),
    Column("name", Text, nullable=False),
    Column("base_url", Text, nullable=False),
    # Nom de la variable d'environnement de la clé, jamais sa valeur.
    Column("api_key_env", Text),
    Column("api_key_param", Text),
    Column("licence_name", Text, nullable=False),
    Column("licence_url", Text, nullable=False),
    Column("attribution", Text, nullable=False),
    Column("storage_right", Text, nullable=False),
    Column("redistribution_right", Text, nullable=False),
    Column("run_time_source", Text, nullable=False),
    Column("quota", JSONB, nullable=False),
    Column("fiche", Text, nullable=False),
    _active(),
    CheckConstraint("(api_key_env IS NULL) = (api_key_param IS NULL)", name="api_key"),
    CheckConstraint(_in("storage_right", DROITS), name="storage_right"),
    CheckConstraint(_in("redistribution_right", DROITS), name="redistribution_right"),
    CheckConstraint(_in("run_time_source", SOURCES_HEURE_RUN), name="run_time_source"),
)

# Modèle numérique sous-jacent (`modele_sous_jacent`) : deux fournisseurs qui servent le même
# modèle ne sont pas des sources indépendantes (architecture §1.2-B).
models = Table(
    "models",
    metadata,
    _id(),
    _code(),
    _active(),
)

# Une source comparée « fournisseur/modèle » du registre (config/providers.yaml).
provider_models = Table(
    "provider_models",
    metadata,
    _id(),
    Column("provider_id", SmallInteger, ForeignKey("providers.id"), nullable=False),
    Column("code", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("model_id", SmallInteger, ForeignKey("models.id")),  # NULL = inconnu
    Column("runs_utc", ARRAY(SmallInteger)),  # NULL = pas de run publié
    Column("max_lead_h", Integer, nullable=False),
    Column("snapshot_every_h", Integer, nullable=False),
    _active(),
    UniqueConstraint("provider_id", "code"),
    CheckConstraint("max_lead_h > 0", name="max_lead_h"),
    CheckConstraint("snapshot_every_h > 0", name="snapshot_every_h"),
)


# Archive brute (#39) : append-only. Un trigger refuse UPDATE, DELETE et TRUNCATE, et le rôle
# applicatif `wsb_app` n'a que SELECT et INSERT (migration 0002). Le corps est dans un blob
# gzip sous WSB_RAW_DIR, à `blob_path` ; la table en garde les métadonnées.
raw_payloads = Table(
    "raw_payloads",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("sha256", Text, nullable=False, unique=True),
    Column("hash_version", SmallInteger, nullable=False),
    # « fournisseur/modèle » du registre, ou « station:<id> ».
    Column("source", Text, nullable=False),
    Column("location", Text),  # code de location (fournisseurs) ; NULL pour la station
    Column("fetched_at", DateTime(timezone=True), nullable=False),
    Column("ingested_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("url", Text, nullable=False),  # clé masquée
    Column("http_status", SmallInteger, nullable=False),
    Column("body_bytes", Integer, nullable=False),
    # sha256 du corps brut (non compressé) : intégrité du blob. Différent de `sha256`, qui
    # identifie le contenu pour le dédoublonnage selon les règles de chaque producteur.
    Column("body_sha256", Text, nullable=False),
    Column("blob_path", Text, nullable=False, unique=True),
    # Non NULL : archivé mais ignoré par la normalisation (docs/collecte.md).
    Column("quarantine_reason", Text),
    CheckConstraint("sha256 ~ '^[0-9a-f]{64}$'", name="sha256"),
    CheckConstraint("body_sha256 ~ '^[0-9a-f]{64}$'", name="body_sha256"),
    CheckConstraint("hash_version > 0", name="hash_version"),
    CheckConstraint(f"source ~ '{SOURCE_RE}'", name="source"),
    CheckConstraint("http_status BETWEEN 100 AND 599", name="http_status"),
    CheckConstraint("body_bytes >= 0", name="body_bytes"),
    Index(None, "source", "fetched_at"),
)


# Données normalisées (#40). Les cinq tables sont en ajout seul (migration 0004).
# Les flags initiaux restent sur l'observation ; les contrôles ultérieurs ajoutent des
# qc_events, sans modifier la mesure. Les fenêtres sont étiquetées par leur fin UTC.
def _mesure() -> list[SchemaItem]:
    return [
        Column("valid_time", DateTime(timezone=True), nullable=False),
        Column("value", Double, nullable=False),
        Column("window_start", DateTime(timezone=True)),
        Column("window_end", DateTime(timezone=True)),
        CheckConstraint(
            "value > '-Infinity'::float8 AND value < 'Infinity'::float8", name="value_finite"
        ),
        CheckConstraint(
            "(window_start IS NULL AND window_end IS NULL) OR "
            "(window_start IS NOT NULL AND window_end IS NOT NULL "
            "AND window_start < window_end AND window_end = valid_time)",
            name="window",
        ),
    ]


observations = Table(
    "observations",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("station_id", SmallInteger, ForeignKey("stations.id"), nullable=False),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    *_mesure(),
    Column("qc_flags", ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")),
    Column("payload_id", BigInteger, ForeignKey("raw_payloads.id"), nullable=False),
    UniqueConstraint("station_id", "variable_id", "valid_time"),
    Index(None, "valid_time"),
)

# Stations officielles voisines (#169) : vérité de contrôle pour la dérive du capteur (#170),
# jamais une source de prévision ni une station du réseau local. Référentiel (seed).
external_stations = Table(
    "external_stations",
    metadata,
    _id(),
    _code(),
    Column("name", Text, nullable=False),
    Column("network", Text, nullable=False),
    # Identifiant de la station dans son réseau (ECCC : CLIMATE_IDENTIFIER).
    Column("network_station_id", Text, nullable=False),
    Column("lat", Double, nullable=False),
    Column("lon", Double, nullable=False),
    Column("elevation_m", Double, nullable=False),
    _active(),
    UniqueConstraint("network", "network_station_id"),
    CheckConstraint(_in("network", RESEAUX_EXTERNES), name="network"),
    CheckConstraint("lat BETWEEN -90 AND 90", name="lat"),
    CheckConstraint("lon BETWEEN -180 AND 180", name="lon"),
)

station_neighbours = Table(
    "station_neighbours",
    metadata,
    _id(),
    Column("station_id", SmallInteger, ForeignKey("stations.id"), nullable=False),
    Column("external_station_id", SmallInteger, ForeignKey("external_stations.id"), nullable=False),
    Column("distance_km", Double, nullable=False),  # orthodromique, depuis la config
    _active(),
    UniqueConstraint("station_id", "external_station_id"),
    CheckConstraint("distance_km > 0", name="distance_km"),
)

# Mêmes champs que `observations`, rattachés à une station externe. Ajout seul (0017).
observations_external = Table(
    "observations_external",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("external_station_id", SmallInteger, ForeignKey("external_stations.id"), nullable=False),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    *_mesure(),
    Column("qc_flags", ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")),
    Column("payload_id", BigInteger, ForeignKey("raw_payloads.id"), nullable=False),
    UniqueConstraint("external_station_id", "variable_id", "valid_time"),
    Index(None, "valid_time"),
)

forecast_runs = Table(
    "forecast_runs",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    # Source fournisseur/modèle, y compris les modèles propriétaires non identifiés.
    Column("provider_model_id", SmallInteger, ForeignKey("provider_models.id"), nullable=False),
    Column("location_id", SmallInteger, ForeignKey("locations.id"), nullable=False),
    Column("issued_at", DateTime(timezone=True)),
    Column("fetched_at", DateTime(timezone=True), nullable=False),
    Column("payload_id", BigInteger, ForeignKey("raw_payloads.id"), nullable=False),
    CheckConstraint("issued_at <= fetched_at", name="issued_at"),
    Index(
        "uq_forecast_runs_known_run",
        "provider_model_id",
        "location_id",
        "issued_at",
        unique=True,
        postgresql_where=text("issued_at IS NOT NULL"),
    ),
    # Sans heure de run publiée : on identifie le snapshot, jamais un faux run.
    Index(
        "uq_forecast_runs_snapshot",
        "provider_model_id",
        "location_id",
        "fetched_at",
        unique=True,
        postgresql_where=text("issued_at IS NULL"),
    ),
)

forecasts = Table(
    "forecasts",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("run_id", BigInteger, ForeignKey("forecast_runs.id"), nullable=False),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    *_mesure(),
    # Calculé à l'insertion depuis forecast_runs. NULL si issued_at est inconnu.
    Column("lead_time_hours", Double),
    Column("probability", Double),  # fraction [0, 1], NULL pour une prévision déterministe
    # Un run peut être complété par plusieurs payloads : provenance de chaque valeur.
    Column("payload_id", BigInteger, ForeignKey("raw_payloads.id"), nullable=False),
    CheckConstraint(
        "lead_time_hours >= 0 AND lead_time_hours < 'Infinity'::float8", name="lead_time_hours"
    ),
    CheckConstraint("probability BETWEEN 0 AND 1", name="probability"),
    UniqueConstraint("run_id", "valid_time", "variable_id"),
    Index(None, "valid_time"),
    Index(None, "payload_id"),
)

# Suivi des payloads fournisseur normalisés (#137), en ajout seul (migration 0011). Un payload
# est traité pour une version du normaliseur dès qu'une ligne existe, succès ou échec : il
# n'est plus re-parsé au passage suivant, sauf retraitement explicite. `raw_payloads` reste
# intact. `motif` (échec seulement) : type et message tronqué de l'erreur.
NORMALISATION_RESULTATS = ("succes", "echec")

payload_normalisations = Table(
    "payload_normalisations",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("payload_id", BigInteger, ForeignKey("raw_payloads.id"), nullable=False),
    Column("version_normaliseur", Text, nullable=False),
    Column("traite_le", DateTime(timezone=True), nullable=False, server_default=func.now()),
    Column("resultat", Text, nullable=False),
    Column("nb_runs", Integer, nullable=False),  # runs nouvellement insérés
    Column("nb_previsions", Integer, nullable=False),  # prévisions nouvellement insérées
    Column("motif", Text),
    CheckConstraint(
        "resultat IN (" + ", ".join(f"'{r}'" for r in NORMALISATION_RESULTATS) + ")",
        name="resultat",
    ),
    CheckConstraint(
        "(resultat = 'echec') = (motif IS NOT NULL) "
        "AND nb_runs >= 0 AND nb_previsions >= 0 "
        "AND (resultat = 'succes' OR (nb_runs = 0 AND nb_previsions = 0))",
        name="bilan",
    ),
    Index(None, "payload_id", "version_normaliseur"),
)

qc_events = Table(
    "qc_events",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("station_id", SmallInteger, ForeignKey("stations.id"), nullable=False),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    Column("observation_id", BigInteger, ForeignKey("observations.id")),
    Column("window_start", DateTime(timezone=True), nullable=False),
    Column("window_end", DateTime(timezone=True), nullable=False),
    Column("flag", Text, nullable=False),
    Column("details", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("algorithm_version", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint("window_start <= window_end", name="window"),
    Index(None, "station_id", "variable_id", "window_start"),
)

provider_incidents = Table(
    "provider_incidents",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("provider_id", SmallInteger, ForeignKey("providers.id"), nullable=False),
    Column("location_id", SmallInteger, ForeignKey("locations.id")),
    Column("payload_id", BigInteger, ForeignKey("raw_payloads.id")),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("kind", Text, nullable=False),
    Column("message", Text, nullable=False),  # jamais de secret ni d'URL non masquée
    Column("details", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Index(None, "provider_id", "occurred_at"),
)

# Un appel HTTP fournisseur par ligne, enregistré avant l'envoi (#54) : compteur de quota
# persistant, compté par jour UTC. Ajout seul, comme les journaux de #40.
provider_calls = Table(
    "provider_calls",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("provider_id", SmallInteger, ForeignKey("providers.id"), nullable=False),
    Column("called_at", DateTime(timezone=True), nullable=False),
    Index(None, "provider_id", "called_at"),
)

# Données dérivées (#60) : recalculables depuis observations et forecasts, versionnées par
# `algorithm_version`. Pas en ajout seul : seul `qc_ok` est rafraîchi quand le QC évolue.
LEAD_BINS = ("0-6", "6-24", "24-48", "48-72", "72+")

pairs = Table(
    "pairs",
    metadata,
    Column("algorithm_version", Text, primary_key=True),
    Column("forecast_id", BigInteger, ForeignKey("forecasts.id"), primary_key=True),
    Column("observation_id", BigInteger, ForeignKey("observations.id"), primary_key=True),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    Column("valid_time", DateTime(timezone=True), nullable=False),
    # NULL si l'émission du run est inconnue (snapshot) : la paire n'entre dans aucune tranche.
    Column("lead_time_hours", Double),
    Column("lead_bin", Text),
    Column("error", Double, nullable=False),  # prévision - observation
    Column("qc_ok", Boolean, nullable=False),
    CheckConstraint(
        "lead_bin IN (" + ", ".join(f"'{b}'" for b in LEAD_BINS) + ")", name="lead_bin"
    ),
    CheckConstraint("(lead_time_hours IS NULL) = (lead_bin IS NULL)", name="lead"),
    Index(None, "variable_id", "valid_time"),
)

# Agrégats de métriques (#61) : recalculables depuis `pairs`, versionnés par `algorithm_version`.
# Fenêtre et strate (#143) : `jour` = une journée UTC, sans IC (`sans_ic`) ; `30j`, `90j` et
# `cumul` = fenêtres glissantes stratifiées avec IC 95 % bootstrap. Un score n'est exploitable
# que si `statut = 'ok'` (IC présents) ; sous l'effectif minimal : `insufficient_data`.
FENETRES = ("jour", "30j", "90j", "cumul")
STRATE_TYPES = ("toutes", "heure", "saison", "precipitation", "vent")
STATUTS_METRIQUES = ("ok", "insufficient_data", "sans_ic")
IC_METRIQUES = ("me", "mae", "rmse")


def _dans(colonne: str, valeurs: tuple[str, ...]) -> str:
    return f"{colonne} IN (" + ", ".join(f"'{v}'" for v in valeurs) + ")"


metric_aggregates = Table(
    "metric_aggregates",
    metadata,
    Column("algorithm_version", Text, primary_key=True),
    Column("provider_model_id", SmallInteger, ForeignKey("provider_models.id"), primary_key=True),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), primary_key=True),
    Column("lead_bin", Text, primary_key=True),
    Column("fenetre", Text, primary_key=True),
    Column("period_start", DateTime(timezone=True), primary_key=True),
    Column("period_end", DateTime(timezone=True), primary_key=True),
    Column("strate_type", Text, primary_key=True),
    Column("strate", Text, primary_key=True),
    Column("n", Integer, nullable=False),
    Column("me", Double, nullable=False),
    Column("mae", Double, nullable=False),
    Column("rmse", Double, nullable=False),
    Column("sigma", Double, nullable=False),
    Column("mae_debiaisee", Double, nullable=False),
    Column("statut", Text, nullable=False),
    *(Column(f"{m}_ci_{borne}", Double) for m in IC_METRIQUES for borne in ("low", "high")),
    CheckConstraint(_dans("lead_bin", LEAD_BINS), name="lead_bin"),
    CheckConstraint(_dans("fenetre", FENETRES), name="fenetre"),
    CheckConstraint(_dans("strate_type", STRATE_TYPES), name="strate_type"),
    CheckConstraint("(strate_type = 'toutes') = (strate = 'toutes')", name="strate"),
    CheckConstraint(_dans("statut", STATUTS_METRIQUES), name="statut"),
    CheckConstraint("period_start <= period_end", name="period"),
    CheckConstraint("n > 0", name="n"),
    CheckConstraint(
        "mae >= 0 AND rmse >= 0 AND sigma >= 0 AND mae_debiaisee >= 0",
        name="non_negative",
    ),
    # IC présents si et seulement si `ok` ; bornes ordonnées.
    CheckConstraint(
        " AND ".join(
            f"((statut = 'ok') = ({m}_ci_low IS NOT NULL AND {m}_ci_high IS NOT NULL))"
            f" AND ({m}_ci_low IS NULL) = ({m}_ci_high IS NULL)"
            f" AND ({m}_ci_low IS NULL OR {m}_ci_low <= {m}_ci_high)"
            for m in IC_METRIQUES
        ),
        name="ci",
    ),
    Index(None, "variable_id", "period_start", "period_end"),
    Index(None, "fenetre", "period_end"),  # dernière fenêtre calculée (Grafana)
)

# Journal des décisions (#200, architecture §12.4) : quelle source retenir par cellule
# (variable, tranche d'échéance, fenêtre) sur une période. Contrairement aux autres tables
# dérivées, ajout seul (trigger `ajout_seul()`, `wsb_app` limité à SELECT et INSERT) : un
# recalcul ajoute une décision, ne réécrit jamais, pour comparer les décisions passées. La
# décision courante d'une cellule est la plus récente (`decide_le`, puis `id`).
# `candidats` : liste JSON d'un objet par source comparée (`wsb.pipeline.selections`).
# Seules les fenêtres avec IC sont décidables (`jour` n'en a pas).
FENETRES_DECISION = ("30j", "90j", "cumul")
STATUTS_SELECTION = ("selected", "tied", "insufficient_data")
# Score qui départage les candidats (#257) : `mae` (plus petit = meilleur) ou `ets` au seuil
# `seuil` en mm (plus grand = meilleur, pluie).
SCORES_SELECTION = ("mae", "ets")

selections = Table(
    "selections",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), nullable=False),
    Column("lead_bin", Text, nullable=False),
    Column("fenetre", Text, nullable=False),
    Column("period_start", DateTime(timezone=True), nullable=False),
    Column("period_end", DateTime(timezone=True), nullable=False),
    Column("status", Text, nullable=False),
    # Source retenue et sa P(meilleur) : présentes si et seulement si `selected`.
    Column("provider_model_id", SmallInteger, ForeignKey("provider_models.id")),
    Column("p_meilleur", Double),
    Column("candidats", JSONB, nullable=False),
    Column("motif", Text, nullable=False),
    Column("algorithm_version", Text, nullable=False),
    Column("decide_le", DateTime(timezone=True), nullable=False),
    Column("valide_jusqu_au", DateTime(timezone=True), nullable=False),
    # Hystérésis (#201) : source retenue par la règle sur la période mais pas encore adoptée.
    Column("challenger_id", SmallInteger, ForeignKey("provider_models.id")),
    # Score de la décision (#257) ; les décisions antérieures sont des MAE.
    Column("score", Text, nullable=False, server_default=text("'mae'")),
    Column("seuil", Double),
    CheckConstraint(_dans("lead_bin", LEAD_BINS), name="lead_bin"),
    CheckConstraint(_dans("fenetre", FENETRES_DECISION), name="fenetre"),
    CheckConstraint(_dans("status", STATUTS_SELECTION), name="status"),
    CheckConstraint("period_start < period_end", name="period"),
    # Une décision ne s'appuie que sur des données passées, et expire après avoir été prise.
    CheckConstraint("decide_le >= period_end AND valide_jusqu_au > decide_le", name="validite"),
    CheckConstraint(
        "(status = 'selected') = (provider_model_id IS NOT NULL)"
        " AND (provider_model_id IS NULL) = (p_meilleur IS NULL)"
        " AND (p_meilleur IS NULL OR p_meilleur BETWEEN 0 AND 1)",
        name="retenue",
    ),
    # Liste JSON ; la source retenue en fait partie ; un ex æquo départage au moins deux
    # sources. CASE : PostgreSQL ne garantit pas l'ordre d'évaluation d'un AND.
    CheckConstraint(
        "CASE WHEN jsonb_typeof(candidats) <> 'array' THEN false"
        " WHEN status = 'selected' THEN candidats @> jsonb_build_array("
        "jsonb_build_object('provider_model_id', provider_model_id))"
        " WHEN status = 'tied' THEN jsonb_array_length(candidats) >= 2"
        " ELSE true END",
        name="candidats",
    ),
    CheckConstraint("motif <> ''", name="motif"),
    CheckConstraint("algorithm_version <> ''", name="algorithm_version"),
    # Hystérésis (#201) : source retenue par la règle mais pas encore adoptée.
    CheckConstraint(
        "challenger_id IS NULL OR (status = 'selected'"
        " AND challenger_id <> provider_model_id"
        " AND candidats @> jsonb_build_array("
        "jsonb_build_object('provider_model_id', challenger_id)))",
        name="challenger",
    ),
    CheckConstraint(_dans("score", SCORES_SELECTION), name="score"),
    # Un seuil (mm, > 0) pour l'ETS et lui seul.
    CheckConstraint(
        "(score = 'ets') = (seuil IS NOT NULL)"
        " AND (seuil IS NULL OR (seuil > 0 AND seuil < 'Infinity'))",
        name="seuil",
    ),
    # Dernière décision par cellule.
    Index(None, "variable_id", "lead_bin", "fenetre", "decide_le"),
    # Une seule décision par période et par algorithme (#236) : un rejeu concurrent échoue.
    Index(
        "ux_selections_periode",
        "variable_id",
        "lead_bin",
        "fenetre",
        "period_end",
        "algorithm_version",
        unique=True,
    ),
)

# Complétude journalière (#180) : copie de `wsb.completude.bilan_journalier`, seul calcul,
# écrite par le job `completude` et `wsb completude`. Table dérivée : les lignes d'un jour sont
# remplacées à chaque recalcul (rattrapage WU `history/all`). `lieu` : NULL pour une station.
COMPLETUDE_TYPES = ("station", "fournisseur")

completude_journaliere = Table(
    "completude_journaliere",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("jour", Date, nullable=False),
    Column("type", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("lieu", Text),
    Column("recus", Integer, nullable=False),
    Column("attendus", Double, nullable=False),
    Column("pourcentage", Double, nullable=False),
    Column("calcule_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
    CheckConstraint(_dans("type", COMPLETUDE_TYPES), name="type"),
    CheckConstraint("(type = 'station') = (lieu IS NULL)", name="lieu"),
    CheckConstraint("recus >= 0 AND attendus > 0", name="comptes"),
    CheckConstraint("pourcentage >= 0 AND pourcentage <= 100", name="pourcentage"),
    Index(
        "ux_completude_journaliere_jour_source_lieu",
        "jour",
        "source",
        "lieu",
        unique=True,
        postgresql_nulls_not_distinct=True,
    ),
)

# Exécutions des jobs planifiés (#65), lues par le monitoring (#67). Une ligne par lancement :
# `en_cours` jusqu'à la fin (une ligne restée `en_cours` signale un processus tué), `saute`
# quand le verrou anti-chevauchement est déjà pris. `detail` : bilan court ou type d'erreur.
JOB_STATUTS = ("en_cours", "succes", "echec", "saute")

job_runs = Table(
    "job_runs",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("job", Text, nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", Text, nullable=False),
    Column("detail", Text),
    CheckConstraint("status IN (" + ", ".join(f"'{s}'" for s in JOB_STATUTS) + ")", name="status"),
    CheckConstraint(
        "(status = 'en_cours') = (finished_at IS NULL) "
        "AND (finished_at IS NULL OR finished_at >= started_at)",
        name="fin",
    ),
    Index(None, "job", "started_at"),
)


climate_normals = Table(
    "climate_normals",
    metadata,
    Column("location_id", SmallInteger, ForeignKey("locations.id"), primary_key=True),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), primary_key=True),
    Column("month", SmallInteger, primary_key=True),
    Column("value", Double, nullable=False),
    Column("climate_id", Text, nullable=False),
    Column("station_name", Text, nullable=False),
    Column("payload_id", BigInteger, ForeignKey("raw_payloads.id"), nullable=False),
    Column("selection_payload_id", BigInteger, ForeignKey("raw_payloads.id"), nullable=False),
    CheckConstraint("month BETWEEN 1 AND 12", name="month"),
    CheckConstraint(
        "value > '-Infinity'::float8 AND value < 'Infinity'::float8", name="value_finite"
    ),
)


# Alertes de monitoring (#67) : une ligne par épisode d'une condition, soldée (`resolved_at`)
# au rétablissement, jamais supprimée. Au plus un épisode ouvert par clé.
alerts = Table(
    "alerts",
    metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("cle", Text, nullable=False),
    Column("message", Text, nullable=False),
    Column("opened_at", DateTime(timezone=True), nullable=False),
    Column("resolved_at", DateTime(timezone=True)),
    CheckConstraint("resolved_at IS NULL OR resolved_at >= opened_at", name="fin"),
    Index(
        "ux_alerts_cle_ouverte", "cle", unique=True, postgresql_where=text("resolved_at IS NULL")
    ),
)


# Probabilité d'être la meilleure source (#198, §12.2) : recalculable depuis `pairs`, versionnée
# par `algorithm_version`. Une ligne par source d'une cellule `(variable, lead_bin, fenêtre,
# période)` ; `p_meilleur` = fraction des réplicats bootstrap par blocs où la source a le plus
# petit MAE sur les instants communs à toutes les sources de la cellule. Aucun score composite
# ni normalisé : la confiance publiée est cette probabilité, rien d'autre.
FENETRES_FIABILITE = ("90j", "cumul")
STATUTS_FIABILITE = ("ok", "insufficient_data", "source_unique")

reliability_scores = Table(
    "reliability_scores",
    metadata,
    Column("algorithm_version", Text, primary_key=True),
    Column("variable_id", SmallInteger, ForeignKey("variables.id"), primary_key=True),
    Column("lead_bin", Text, primary_key=True),
    Column("fenetre", Text, primary_key=True),
    Column("period_end", DateTime(timezone=True), primary_key=True),
    Column("provider_model_id", SmallInteger, ForeignKey("provider_models.id"), primary_key=True),
    Column("period_start", DateTime(timezone=True), nullable=False),
    Column("statut", Text, nullable=False),
    Column("n", Integer, nullable=False),  # paires de la source sur les instants communs
    Column("n_instants", Integer, nullable=False),  # valid_time communs à toutes les sources
    Column("mae", Double),  # MAE de la source sur les instants communs ; NULL si n = 0
    Column("p_meilleur", Double),
    Column("bloc", Integer),  # longueur de bloc en créneaux de la grille ; NULL si non calculée
    Column("replicats", Integer, nullable=False),
    Column("graine", Integer, nullable=False),
    CheckConstraint(_dans("lead_bin", LEAD_BINS), name="lead_bin"),
    CheckConstraint(_dans("fenetre", FENETRES_FIABILITE), name="fenetre"),
    CheckConstraint(_dans("statut", STATUTS_FIABILITE), name="statut"),
    CheckConstraint("period_start <= period_end", name="period"),
    CheckConstraint("n >= 0 AND n_instants >= 0 AND replicats > 0", name="effectifs"),
    CheckConstraint("(mae IS NULL) = (n = 0) AND (mae IS NULL OR mae >= 0)", name="mae"),
    # P(meilleur) présente si et seulement si `ok`, dans [0, 1].
    CheckConstraint(
        "((statut = 'ok') = (p_meilleur IS NOT NULL))"
        " AND (p_meilleur IS NULL OR (p_meilleur >= 0 AND p_meilleur <= 1))",
        name="p_meilleur",
    ),
    CheckConstraint("bloc IS NULL OR bloc > 0", name="bloc"),
    Index(None, "fenetre", "period_end"),
)
