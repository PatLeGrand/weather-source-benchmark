"""Extraction ponctuelle MSC GeoMet WMS, sans conversion."""

import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from wsb.providers.base import (
    ForecastPoint,
    Location,
    PayloadError,
    ProviderAdapter,
    RawPayload,
    register,
)

# Marge par défaut après le run quand le registre ne fixe pas de délai (RDPS, HRDPS).
DELAI_DEFAUT_H = 4

# Suffixes d'unité acceptés dans `title_en` ; la direction GDPS/RDPS est titrée « [deg true] »
# (constaté le 2026-12-17), celle du HRDPS « [°] ».
UNITES_TITRE = {
    "degC": ("°C",),
    "percent": ("%",),
    "Pa": ("Pa",),
    "m/s": ("m/s",),
    "deg": ("°", "deg true"),
    "mm": ("mm",),
}


@register
class GeoMetAdapter(ProviderAdapter):
    fournisseur_id = "environnement-canada"

    def _hours(self) -> list[int]:
        hours: list[int] = []
        previous = None
        for segment in self.source.modele.pas:
            start = 0 if previous is None else previous + segment.pas_h
            hours.extend(range(start, segment.jusqu_a_h + 1, segment.pas_h))
            previous = segment.jusqu_a_h
        return hours

    def fetch(self, location: Location) -> list[RawPayload]:
        # Délai de publication WMS du registre (qui cale aussi l'heure de collecte), sinon 4 h.
        delay = self.source.modele.delai_publication_h or DELAI_DEFAUT_H
        limit = self._now() - timedelta(hours=delay)
        if not self.source.modele.runs_utc:
            raise PayloadError("cycles GEM absents")
        run = limit.replace(minute=0, second=0, microsecond=0)
        while run.hour not in (self.source.modele.runs_utc or []):
            run -= timedelta(hours=1)
        result = []
        for variable in self.source.variables.values():
            for hour in self._hours():
                if variable.echeance_min_h is not None and hour < variable.echeance_min_h:
                    continue
                if variable.echeance_max_h is not None and hour > variable.echeance_max_h:
                    continue
                if hour == 0 and variable.semantique == "somme_heure_precedente":
                    continue
                layer = variable.champ
                if not isinstance(layer, str):
                    raise PayloadError("couche WMS invalide")
                result.append(
                    self._get(
                        location,
                        {
                            "CRS": "EPSG:4326",
                            "STYLES": "",
                            "WIDTH": 101,
                            "HEIGHT": 101,
                            "I": 50,
                            "J": 50,
                            "BBOX": (
                                f"{location.lat - 0.5},{location.lon - 0.5},"
                                f"{location.lat + 0.5},{location.lon + 0.5}"
                            ),
                            "LAYERS": layer,
                            "QUERY_LAYERS": layer,
                            "TIME": (run + timedelta(hours=hour)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "DIM_REFERENCE_TIME": run.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        },
                    )
                )
        return result

    def _parse(self, payload: RawPayload) -> list[ForecastPoint]:
        if payload.http_status == 200 and payload.body.lstrip().startswith(b"<"):
            # Corps non fiable : regex bornée aux premiers octets (rapport WMS ~500 o).
            exception = re.search(
                rb"<(?:[\w.-]+:)?ServiceException\b([^>]*)>([^<]*)"
                rb"</(?:[\w.-]+:)?ServiceException\s*>",
                payload.body[:4096],
                re.DOTALL,
            )
            if exception:
                attributes, content = exception.groups()
                exception_code = re.search(rb"\bcode\s*=\s*['\"]([^'\"]*)['\"]", attributes)
                locator = re.search(rb"\blocator\s*=\s*['\"]([^'\"]*)['\"]", attributes)
                code_text = (
                    exception_code[1].decode("utf-8", errors="replace")
                    if exception_code
                    else "inconnu"
                )
                locator_text = (
                    f" ({locator[1].decode('utf-8', errors='replace')})" if locator else ""
                )
                message = " ".join(content.decode("utf-8", errors="replace").split())[:200]
                raise PayloadError(
                    f"{self.source.id} : exception WMS {code_text}{locator_text} : {message}"
                )
            raise PayloadError(f"{self.source.id} : réponse XML inattendue")
        data = payload.json_body()
        if data == {}:
            raise PayloadError(f"{self.source.id} : aucune valeur au point (réponse GeoMet vide)")
        query = parse_qs(urlsplit(payload.url).query)
        layer = data["layer"]
        matches = [
            (code, v) for code, v in self.source.variables_connues.items() if v.champ == layer
        ]
        if (
            len(matches) != 1
            or query.get("LAYERS") != [layer]
            or query.get("QUERY_LAYERS") != [layer]
        ):
            raise PayloadError("couche WMS incohérente")
        code, variable = matches[0]
        if data["type"] != "FeatureCollection" or len(data["features"]) != 1:
            raise PayloadError("un unique point WMS est requis")
        feature = data["features"][0]
        if feature["type"] != "Feature" or feature["geometry"]["type"] != "Point":
            raise PayloadError("géométrie WMS invalide")
        props = feature["properties"]
        dates = []
        for field, parameter in (("dim_reference_time", "DIM_REFERENCE_TIME"), ("time", "TIME")):
            value = props[field]
            if (
                not isinstance(value, str)
                or not value.endswith("Z")
                or query.get(parameter) != [value]
            ):
                raise PayloadError("temps WMS incohérent")
            dates.append(datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC))
        run, valid = dates
        hour = (valid - run).total_seconds() / 3600
        if run.minute or run.second or run.hour not in (self.source.modele.runs_utc or []):
            raise PayloadError("cycle GEM invalide")
        if (
            hour not in self._hours()
            or (variable.echeance_min_h is not None and hour < variable.echeance_min_h)
            or (variable.echeance_max_h is not None and hour > variable.echeance_max_h)
            or (hour == 0 and variable.semantique == "somme_heure_precedente")
        ):
            raise PayloadError("échéance GEM invalide")
        title = props.get("title_en")
        if not isinstance(title, str) or not title.endswith(
            tuple(f"[{u}]" for u in UNITES_TITRE[variable.unite_source])
        ):
            raise PayloadError("unité WMS inattendue")
        return [self.point(payload, code, run, valid, props["value"])]
