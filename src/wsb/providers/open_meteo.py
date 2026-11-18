"""Open-Meteo Single Runs : une réponse brute et un run identifié par source."""

import logging
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, urlsplit

from wsb.providers.base import (
    ForecastPoint,
    Location,
    PayloadError,
    ProviderAdapter,
    RawPayload,
    register,
)

log = logging.getLogger(__name__)

# Marge de disponibilité prudente, pas une heure d'émission ni une garantie fournisseur.
API_UNITS = {"°C": "degC", "%": "percent", "hPa": "hPa", "m/s": "m/s", "°": "deg", "mm": "mm"}


@register
class OpenMeteoAdapter(ProviderAdapter):
    fournisseur_id = "open-meteo"

    def _run(self) -> datetime:
        now = self._now()
        if now.utcoffset() != timedelta(0):
            raise ValueError("horloge non UTC")
        delay = self.source.modele.delai_publication_h
        if delay is None:
            raise ValueError("délai de publication absent")
        cutoff = now.astimezone(UTC) - timedelta(hours=delay)
        runs = self.source.modele.runs_utc
        if not runs:
            raise ValueError("cycles du modèle absents")
        candidates = [
            (cutoff - timedelta(days=day)).replace(hour=hour, minute=0, second=0, microsecond=0)
            for day in (0, 1)
            for hour in runs
        ]
        return max(run for run in candidates if run <= cutoff)

    def _horizon(self, run: datetime) -> int:
        return self.source.modele.echeances_par_cycle_h.get(
            run.hour, self.source.modele.echeance_max_h
        )

    def _fields(self) -> dict[str, str]:
        fields = {}
        for code, variable in self.source.variables.items():
            if not isinstance(variable.champ, str) or not variable.champ.startswith("hourly."):
                raise ValueError("champ Open-Meteo non horaire")
            fields[code] = variable.champ.removeprefix("hourly.")
        return fields

    def fetch(self, location: Location) -> list[RawPayload]:
        run = self._run()
        return [
            self._get(
                location,
                {
                    "latitude": str(location.lat),
                    "longitude": str(location.lon),
                    "hourly": ",".join(self._fields().values()),
                    "run": run.strftime("%Y-%m-%dT%H:%M"),
                    "forecast_hours": self._horizon(run) + 1,
                },
            )
        ]

    def _archived_run(self, payload: RawPayload) -> tuple[datetime, int, list[str]]:
        url = urlsplit(payload.url)
        base = urlsplit(str(self.source.fournisseur.url_base))
        if (url.scheme, url.netloc, url.path) != (
            base.scheme,
            base.netloc,
            base.path,
        ) or url.fragment:
            raise PayloadError("URL Single Runs inattendue")
        pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
        query = dict(pairs)
        if len(query) != len(pairs):
            raise PayloadError("paramètre URL en double")
        # Seule la sémantique de l'appel archivé compte, pas les paramètres
        # opérationnels ni l'ordre/sélection des variables d'aujourd'hui.
        if query.get("models") != self.source.modele_id:
            raise PayloadError("modèle archivé incompatible")
        semantics = {
            "wind_speed_unit": ("kmh", {"ms"}),
            "temperature_unit": ("celsius", {"celsius"}),
            "precipitation_unit": ("mm", {"mm"}),
            "timezone": ("GMT", {"GMT", "UTC"}),
            "timeformat": ("iso8601", {"unixtime"}),
        }
        for key, (default, accepted) in semantics.items():
            if query.get(key, default) not in accepted:
                raise PayloadError(f"paramètre sémantique incompatible : {key}")
        fields = query["hourly"].split(",")
        if not all(fields) or len(fields) != len(set(fields)):
            raise PayloadError("champs archivés vides ou en double")
        count_text = query["forecast_hours"]
        if not re.fullmatch(r"[1-9][0-9]*", count_text):
            raise PayloadError("forecast_hours entier positif exigé")
        count = int(count_text)
        if count > self.source.modele.echeance_max_h + 1:
            raise PayloadError("horizon archivé hors maximum du modèle")
        text = query["run"]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:00", text):
            raise PayloadError("run UTC invalide")
        run = datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)
        # Validation des coordonnées archivées, sans les comparer à la maille retournée.
        Location(
            id=payload.location_id, lat=float(query["latitude"]), lon=float(query["longitude"])
        )
        return run, count, fields

    def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
        run, count, archived_fields = self._archived_run(payload)
        data = payload.json_body()
        if (
            not isinstance(data, dict)
            or type(data.get("utc_offset_seconds")) is not int
            or data["utc_offset_seconds"] != 0
        ):
            raise PayloadError("réponse non UTC ou structure inattendue")
        known = self.source.variables_connues
        catalog = {str(v.champ).removeprefix("hourly."): code for code, v in known.items()}
        if any(field not in catalog for field in archived_fields):
            raise PayloadError("champ archivé inconnu du catalogue")
        fields = {catalog[field]: field for field in archived_fields}
        hourly, units = data["hourly"], data["hourly_units"]
        if not isinstance(hourly, dict) or not isinstance(units, dict):
            raise PayloadError("séries horaires absentes")
        expected = {"time", *fields.values()}
        if set(hourly) != expected or set(units) != expected or units["time"] != "unixtime":
            raise PayloadError("champs horaires ou unité de temps inattendus")
        times = hourly["time"]
        if not isinstance(times, list) or not times:
            raise PayloadError("temps horaires absents")
        for code, field in fields.items():
            unit = units[field]
            if not isinstance(unit, str) or API_UNITS.get(unit) != known[code].unite_source:
                raise PayloadError(f"unité inattendue : {field}")
            if not isinstance(hourly[field], list) or len(hourly[field]) != len(times):
                raise PayloadError(f"longueur horaire incohérente : {field}")
        dates = []
        for timestamp in times:
            if type(timestamp) is not int or timestamp % 3600:
                raise PayloadError("timestamp horaire UTC invalide")
            dates.append(datetime.fromtimestamp(timestamp, UTC))
        if dates != sorted(set(dates)):
            raise PayloadError("horaires désordonnés ou en double")
        if dates != [run + timedelta(hours=h) for h in range(count)]:
            raise PayloadError("horizon demandé incomplet ou inattendu")
        # Run publié incomplet (#136, GFS 2026-11-18 06Z) : une variable entièrement nulle
        # sur tout l'horizon n'a pas été publiée pour ce run. Elle est écartée, journalisée,
        # sans perdre les autres. Tout nul = run non publié, erreur explicite.
        absent = {code for code, field in fields.items() if all(v is None for v in hourly[field])}
        if absent == set(fields):
            raise PayloadError(f"run non publié : {run:%Y-%m-%dT%H}Z sans aucune valeur")
        if absent:
            log.warning(
                "%s %s run %sZ : variables non publiées, écartées : %s",
                self.source.id,
                payload.location_id,
                f"{run:%Y-%m-%dT%H}",
                ", ".join(sorted(absent)),
            )
        fields = {code: field for code, field in fields.items() if code not in absent}
        points = []
        for index, date in enumerate(dates):
            for code, field in fields.items():
                value = hourly[field][index]
                variable = known[code]
                if variable.echeance_max_h is not None and index > variable.echeance_max_h:
                    continue
                # Fenêtre initiale sans support antérieur au run. Les seules absences
                # admises sont ces nulls structurels, jamais une valeur invalide intérieure.
                initial_window = (
                    variable.semantique in {"somme_heure_precedente", "max_heure_precedente"}
                    and index < self.source.modele.pas[0].pas_h
                )
                if value is None and initial_window:
                    continue
                # Valider même une valeur initiale exclue : un bool/NaN n'est
                # jamais une absence structurelle. H1/H2 restent exploitables.
                point = self.point(payload, code, run, date, value)
                if index == 0 and initial_window:
                    continue
                points.append(point)
        return points
