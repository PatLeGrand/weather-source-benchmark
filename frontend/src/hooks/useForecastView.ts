import { useMemo, useState } from "react";
import {
  chartRows,
  discardedObservations,
  isAccumulation,
  observationHours,
  observationSeries,
  observationsMessage,
  unitLabel,
  withObservations,
} from "../data";
import type { Endpoints } from "../types";
import { useResource } from "./useResource";

export type ForecastView = ReturnType<typeof useForecastView>;

export function useForecastView(
  places: Endpoints["lieux"] | undefined,
  variables: Endpoints["variables"] | undefined,
  sources: Endpoints["sources"] | undefined,
) {
  const [selectedPlace, setSelectedPlace] = useState("");
  const [selectedVariable, setSelectedVariable] = useState("");
  const [heures, setHeures] = useState(48);
  const place =
    selectedPlace ||
    places?.find((p) => p.code === "montreal")?.code ||
    places?.[0]?.code ||
    "montreal";
  const variable =
    selectedVariable ||
    variables?.find((v) => v.code === "temperature_2m")?.code ||
    variables?.[0]?.code ||
    "temperature_2m";
  const forecasts = useResource(
    "previsions",
    new URLSearchParams({
      lieu: place,
      variable,
      heures: String(heures),
    }).toString(),
  );
  const rows = useMemo(
    () => (forecasts.data ? chartRows(forecasts.data) : []),
    [forecasts.data],
  );
  // Observations de la station : fenêtre passée de même durée que l'horizon, mêmes
  // lieu/variable.
  const heuresPassees = observationHours(heures);
  const observations = useResource(
    "observations",
    new URLSearchParams({
      lieu: place,
      variable,
      heures: String(heuresPassees),
    }).toString(),
  );
  const series = useMemo(
    () => observationSeries(observations.data),
    [observations.data],
  );
  const hasObservations = series.length > 0;
  // Tableau : heures prévues + heures observées (hors points de coupure `null`).
  const tableRows = useMemo(
    () =>
      withObservations(
        rows,
        series.filter((point) => point.observation !== null),
      ),
    [rows, series],
  );
  const observationNote = observations.data
    ? observationsMessage(observations.data)
    : null;
  const discarded = discardedObservations(observations.data);
  const ids = [
    ...new Set(forecasts.data?.series.map((serie) => serie.source) ?? []),
  ];
  const names = Object.fromEntries(
    sources?.map((source) => [source.id, source.nom]) ?? [],
  );
  const unit = unitLabel(
    forecasts.data?.unite ??
      variables?.find((v) => v.code === variable)?.unite ??
      "",
  );
  // Valeurs disponibles par source ; une source sans aucune valeur n'est pas comptée.
  const valued = (forecasts.data?.series ?? [])
    .map((serie) =>
      serie.points.flatMap((point) => (point.v === null ? [] : [point.v])),
    )
    .filter((values) => values.length > 0);
  const noValue = !!forecasts.data?.series.length && valued.length === 0;
  const flat =
    noValue ||
    (valued.length > 0 &&
      valued.every((values) => values.every((v) => v === 0)));
  const missing = (forecasts.data?.series.length ?? 0) - valued.length;
  const zeroMessage = noValue
    ? `Aucune valeur disponible sur ${heures} h`
    : `${
        isAccumulation(variable)
          ? "Aucune précipitation prévue"
          : `Toutes les valeurs disponibles valent 0 ${unit}`
      } sur ${heures} h (${valued.length} source${valued.length > 1 ? "s" : ""}${
        missing ? `, ${missing} sans valeur` : ""
      })`;
  const spreads = rows.flatMap((row) =>
    row.spread === null ? [] : [row.spread],
  );
  const average = spreads.length
    ? spreads.reduce((a, b) => a + b, 0) / spreads.length
    : null;
  const max = spreads.length ? Math.max(...spreads) : null;
  return {
    place,
    variable,
    heures,
    setSelectedPlace,
    setSelectedVariable,
    setHeures,
    forecasts,
    rows,
    heuresPassees,
    observations,
    series,
    hasObservations,
    tableRows,
    observationNote,
    discarded,
    ids,
    names,
    unit,
    flat,
    zeroMessage,
    average,
    max,
  };
}
