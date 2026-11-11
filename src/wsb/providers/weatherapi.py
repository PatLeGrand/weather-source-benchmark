"""WeatherAPI isolé : heures epoch UTC, unités natives et aucune heure de run."""

from datetime import UTC, datetime
from itertools import pairwise

from wsb.providers.base import (
    ForecastPoint,
    Location,
    PayloadError,
    ProviderAdapter,
    RawPayload,
    register,
)


@register
class WeatherAPIAdapter(ProviderAdapter):
    fournisseur_id = "weatherapi"

    def fetch(self, location: Location) -> list[RawPayload]:
        return [self._get(location, {"q": f"{location.lat},{location.lon}"})]

    def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
        data = payload.json_body()
        days = data["forecast"]["forecastday"]
        expected = int(self.source.parametres["days"])
        if not isinstance(days, list) or len(days) != expected:
            raise PayloadError("nombre de jours inattendu")
        rows = []
        for day in days:
            hours = day["hour"]
            if not isinstance(hours, list) or len(hours) != 24:
                raise PayloadError("journée horaire incomplète")
            rows.extend(hours)
        if len(rows) != self.source.modele.echeance_max_h:
            raise PayloadError("horizon WeatherAPI incomplet ou inattendu")
        dates = []
        for row in rows:
            epoch = row["time_epoch"]
            if type(epoch) is not int or not 0 < epoch < 253370764800 or epoch % 3600:
                raise PayloadError("time_epoch invalide")
            dates.append(datetime.fromtimestamp(epoch, UTC))
        if any((b - a).total_seconds() != 3600 for a, b in pairwise(dates)):
            raise PayloadError("trou, doublon ou désordre horaire")
        points = []
        for row, date in zip(rows, dates, strict=True):
            for code, variable in self.source.variables.items():
                if not isinstance(variable.champ, str):
                    raise PayloadError("champ WeatherAPI non scalaire")
                prefix, field = variable.champ.rsplit(".", 1)
                if prefix != "forecast.forecastday.hour":
                    raise PayloadError("chemin WeatherAPI inattendu")
                points.append(self.point(payload, code, None, date, row[field]))
        return points
