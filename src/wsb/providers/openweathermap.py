"""Adaptateur OpenWeatherMap 5 day / 3 hour : valeurs et unités du fournisseur, sans run."""

from datetime import UTC, datetime
from itertools import pairwise
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from wsb.providers.base import (
    ForecastPoint,
    Location,
    PayloadError,
    ProviderAdapter,
    RawPayload,
    register,
)

DT_MAX = int(datetime(9999, 1, 1, tzinfo=UTC).timestamp())


@register
class OpenWeatherMapAdapter(ProviderAdapter):
    fournisseur_id = "openweathermap"

    def fetch(self, location: Location) -> list[RawPayload]:
        return [self._get(location, {"lat": str(location.lat), "lon": str(location.lon)})]

    def _check_url(self, payload: RawPayload) -> None:
        url = urlsplit(payload.url)
        base = urlsplit(str(self.source.fournisseur.url_base))
        if (url.scheme, url.netloc, url.path) != (
            base.scheme,
            base.netloc,
            base.path,
        ) or url.fragment:
            raise PayloadError("URL OpenWeatherMap inattendue")
        pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
        query = dict(pairs)
        if len(query) != len(pairs):
            raise PayloadError("paramètre URL en double")
        if query.get("units") != "metric":
            raise PayloadError("units=metric exigé : le corps ne porte pas les unités")
        Location(id=payload.location_id, lat=float(query["lat"]), lon=float(query["lon"]))

    def _value(self, item: dict[str, Any], champ: str | list[str]) -> object:
        paths = [champ] if isinstance(champ, str) else champ
        values = []
        for path in paths:
            _, obj, key = path.split(".")
            if obj not in item and not isinstance(champ, str):
                values.append(0)
                continue
            section = item.get(obj)
            if not isinstance(section, dict) or key not in section:
                raise PayloadError(f"champ absent : {path}")
            value = section[key]
            if not isinstance(champ, str) and (
                isinstance(value, bool) or not isinstance(value, int | float)
            ):
                raise PayloadError(f"valeur non numérique : {path}")
            values.append(value)
        return values[0] if isinstance(champ, str) else sum(values)

    def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
        self._check_url(payload)
        data = payload.json_body()
        if not isinstance(data, dict) or data.get("cod") != "200":
            raise PayloadError("réponse OpenWeatherMap en erreur ou inattendue")
        items = data.get("list")
        count = data.get("cnt")
        if (
            not isinstance(items, list)
            or not items
            or type(count) is not int
            or count != len(items)
        ):
            raise PayloadError("list ou cnt invalide")
        step_h = self.source.modele.pas[0].pas_h
        if len(items) != self.source.modele.echeance_max_h // step_h:
            raise PayloadError("horizon incomplet ou trop long")
        step_s = step_h * 3600
        dates = []
        for item in items:
            dt = item.get("dt") if isinstance(item, dict) else None
            if type(dt) is not int or not 0 < dt < DT_MAX or dt % step_s:
                raise PayloadError("dt invalide, hors bornes ou non aligné")
            date = datetime.fromtimestamp(dt, UTC)
            if item.get("dt_txt") != date.strftime("%Y-%m-%d %H:%M:%S"):
                raise PayloadError("dt_txt incohérent avec dt")
            dates.append(date)
        if any((b - a).total_seconds() != step_s for a, b in pairwise(dates)):
            raise PayloadError("trou, doublon ou désordre dans list")
        return [
            self.point(payload, code, None, date, self._value(item, variable.champ))
            for item, date in zip(items, dates, strict=True)
            for code, variable in self.source.variables.items()
        ]
