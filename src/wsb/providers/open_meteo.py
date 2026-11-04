"""Open-Meteo Single Runs : une réponse brute et un run identifié par source."""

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

# Marge de disponibilité prudente, pas une heure d'émission ni une garantie fournisseur.
PUBLICATION_DELAY = timedelta(hours=6)
API_UNITS = {"°C": "degC", "%": "percent", "hPa": "hPa", "m/s": "m/s", "°": "deg", "mm": "mm"}


@register
class OpenMeteoAdapter(ProviderAdapter):
    fournisseur_id = "open-meteo"

    def _run(self) -> datetime:
        now = self._now()
        if now.utcoffset() != timedelta(0):
            raise ValueError("horloge non UTC")
        cutoff = now.astimezone(UTC) - PUBLICATION_DELAY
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
        # Les cycles intermédiaires IFS n'ont pas les 15 jours des cycles 00/12.
        # Limite conservatrice constatée sur Single Runs (fixtures run06).
        if self.source.modele_id in {"ecmwf_ifs", "ecmwf_ifs025"} and run.hour in {6, 18}:
            return min(self.source.modele.echeance_max_h, 144)
        if self.source.modele_id == "icon_global" and run.hour in {6, 18}:
            return min(self.source.modele.echeance_max_h, 120)
        return self.source.modele.echeance_max_h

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
                    "forecast_hours": self._horizon(run),
                },
            )
        ]

    def _archived_run(self, payload: RawPayload) -> datetime:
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
        required = {
            **{k: str(v) for k, v in self.source.parametres.items()},
            "hourly": ",".join(self._fields().values()),
        }
        if any(query.get(k) != v for k, v in required.items()):
            raise PayloadError("paramètres incompatibles avec la source")
        if set(query) != set(required) | {"run", "latitude", "longitude", "forecast_hours"}:
            raise PayloadError("paramètres URL absents ou inattendus")
        text = query["run"]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:00", text):
            raise PayloadError("run UTC invalide")
        run = datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)
        if run.hour not in (self.source.modele.runs_utc or []):
            raise PayloadError("cycle absent du registre")
        if query["forecast_hours"] != str(self._horizon(run)):
            raise PayloadError("horizon incompatible avec le cycle")
        # Validation des coordonnées archivées, sans les comparer à la maille retournée.
        Location(
            id=payload.location_id, lat=float(query["latitude"]), lon=float(query["longitude"])
        )
        return run

    def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
        run = self._archived_run(payload)
        data = payload.json_body()
        if (
            not isinstance(data, dict)
            or type(data.get("utc_offset_seconds")) is not int
            or data["utc_offset_seconds"] != 0
        ):
            raise PayloadError("réponse non UTC ou structure inattendue")
        fields = self._fields()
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
            if (
                not isinstance(unit, str)
                or API_UNITS.get(unit) != self.source.variables[code].unite_source
            ):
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
        if dates != [run + timedelta(hours=h) for h in range(self._horizon(run))]:
            raise PayloadError("horizon demandé incomplet ou inattendu")
        points = []
        for index, date in enumerate(dates):
            for code, field in fields.items():
                value = hourly[field][index]
                variable = self.source.variables[code]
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
                points.append(self.point(payload, code, run, date, value))
        return points
