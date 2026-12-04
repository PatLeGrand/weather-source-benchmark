import {
  Area,
  Bar,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  local,
  number,
  observationHours,
  sourceColor,
  utc,
  withObservations,
} from "../data";
import type { ChartRow, ObservationPoint } from "../data";

interface ForecastChartProps {
  rows: ChartRow[];
  ids: string[];
  names: Record<string, string>;
  unit: string;
  rain: boolean;
  now: number;
  heures: number;
  dispersion?: boolean;
  /** Observations valides de la station (avec trous `null`) ; courbe tracée si non vide. */
  series?: ObservationPoint[];
}

/** Environ six graduations horaires alignées sur l'heure UTC, sur toute la plage. */
function timeTicks(rows: ChartRow[]): number[] {
  if (!rows.length) return [];
  const hour = 3_600_000;
  const first = rows[0].t;
  const last = rows[rows.length - 1].t;
  const step =
    [3, 6, 12, 24, 48].find((h) => (last - first) / (h * hour) <= 7) ?? 48;
  const ticks: number[] = [];
  const start = Math.ceil(first / (step * hour)) * step * hour;
  for (let t = start; t <= last; t += step * hour) ticks.push(t);
  return ticks;
}
function TimeTick({
  x,
  y,
  payload,
  dated = false,
}: {
  x?: number;
  y?: number;
  payload?: { value: number };
  dated?: boolean;
}) {
  if (!payload) return <g />;
  return (
    <g transform={`translate(${x},${y})`}>
      <title>{utc(payload.value)}</title>
      {dated && (
        <text y={16} textAnchor="middle" fill="var(--muted)" fontSize={11}>
          {new Intl.DateTimeFormat("fr-CA", {
            day: "numeric",
            month: "short",
          }).format(new Date(payload.value))}
        </text>
      )}
      <text
        y={dated ? 31 : 18}
        textAnchor="middle"
        fill="var(--muted)"
        fontSize={11}
      >
        {local(payload.value)}
      </text>
    </g>
  );
}
export function ForecastChart({
  rows,
  ids,
  names,
  unit,
  rain,
  now,
  heures,
  dispersion = false,
  series = [],
}: ForecastChartProps) {
  const observed = !dispersion && series.length > 0;
  // Les prévisions et la bande gardent leurs propres lignes (`data`) : seules les
  // données du graphique (axe, tooltip) incluent les heures observées.
  const chartRows = observed ? withObservations(rows, series) : rows;
  // Pluie : pas de données par série. recharts calcule la largeur des barres sur
  // l'ensemble des abscisses de toutes les séries ; des horodatages en double la
  // ramènent à 0. Les barres n'ont pas besoin de continuité, et les heures ajoutées
  // pour les observations précèdent toujours les prévisions.
  const ownData = observed && !rain;
  const forecastData = ownData ? rows : undefined;
  // Graduations datées dès que l'axe dépasse 48 h (observations comprises).
  const passe = observationHours(heures);
  const dated = heures + (observed ? passe : 0) > 48;
  return (
    <div
      className={dispersion ? "chart chart-small" : "chart"}
      role="img"
      aria-label={
        dispersion
          ? `Écart max–min entre les sources, en ${unit}, sur ${heures} heures`
          : `Prévisions de ${ids.length} sources sur ${heures} heures${observed ? `, avec les observations de la station des ${passe} dernières heures` : ""}, en ${unit}. Valeurs détaillées dans le tableau ci-dessous.`
      }
    >
      <ResponsiveContainer width="100%" height="100%">
        <ComposedChart
          data={chartRows}
          margin={{ top: 25, right: 20, bottom: 5, left: 0 }}
          accessibilityLayer
        >
          <CartesianGrid
            stroke="var(--grid)"
            vertical={false}
            strokeDasharray="3 5"
          />
          <XAxis
            type="number"
            dataKey="t"
            domain={["dataMin", "dataMax"]}
            // Avec des séries à données propres, recharts ne gradue qu'une partie de
            // l'axe : graduations explicites sur toute la plage.
            ticks={observed ? timeTicks(chartRows) : undefined}
            scale="time"
            tick={<TimeTick dated={dated} />}
            tickCount={6}
            tickFormatter={(value: number) => local(value, dated)}
            height={dated ? 45 : 30}
            tickLine={false}
            axisLine={false}
            minTickGap={42}
          />
          <YAxis
            width={48}
            tickLine={false}
            axisLine={false}
            tick={{ fill: "var(--muted)", fontSize: 11 }}
            tickFormatter={number}
            domain={rain || dispersion ? [0, "auto"] : ["auto", "auto"]}
          />
          <Tooltip
            cursor={{ stroke: "var(--muted)", strokeDasharray: "3 3" }}
            content={({ active, payload, label }) => {
              const entries = (active ? (payload ?? []) : []).filter(
                (entry) =>
                  entry.dataKey !== "range" &&
                  entry.value !== null &&
                  entry.value !== undefined,
              );
              return entries.length ? (
                <div className="chart-tooltip">
                  <strong title={utc(Number(label))}>
                    {local(Number(label), true)}
                  </strong>
                  <small>{utc(Number(label))}</small>
                  {entries.map((entry, i) => (
                    <div key={i}>
                      <span style={{ color: entry.color }}>●</span> {entry.name}{" "}
                      <b>
                        {number(Number(entry.value))} {unit}
                      </b>
                    </div>
                  ))}
                </div>
              ) : null;
            }}
          />
          {!dispersion && (
            <Area
              data={forecastData}
              type="linear"
              dataKey="range"
              name="Étendue min–max"
              fill="var(--band)"
              fillOpacity={0.18}
              stroke="none"
              legendType="none"
              tooltipType="none"
              isAnimationActive={false}
              connectNulls={false}
            />
          )}
          {dispersion ? (
            <Area
              dataKey="spread"
              name="Écart max–min"
              type="linear"
              stroke="var(--accent)"
              fill="var(--accent)"
              fillOpacity={0.12}
              strokeWidth={2}
              isAnimationActive={false}
              connectNulls={false}
            />
          ) : (
            ids.map((id, i) =>
              rain ? (
                <Bar
                  key={id}
                  // Bar ignore un `data` propre : il lit les lignes du graphique ; une
                  // ligne ajoutée pour les observations n'a pas de valeur, donc pas de barre.
                  dataKey={(row) =>
                    (row as Partial<ChartRow>).values?.[id] ?? null
                  }
                  name={names[id] ?? id}
                  fill={sourceColor(id)}
                  maxBarSize={8}
                  isAnimationActive={false}
                  radius={[2, 2, 0, 0]}
                />
              ) : (
                <Line
                  key={id}
                  data={forecastData}
                  type="linear"
                  // recharts évalue aussi ce dataKey sur les données des observations (sans values).
                  dataKey={(row) =>
                    (row as Partial<ChartRow>).values?.[id] ?? null
                  }
                  name={names[id] ?? id}
                  stroke={sourceColor(id)}
                  strokeWidth={2.2}
                  strokeDasharray={["", "6 3", "2 3", "9 3 2 3"][i % 4]}
                  dot={false}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              ),
            )
          )}
          {observed && (
            // Trait plein épais, neutre, avec points : distinct des prévisions.
            <Line
              data={ownData ? series : undefined}
              type="linear"
              dataKey="observation"
              name="Observations (station)"
              stroke="var(--text)"
              strokeWidth={3}
              dot={{ r: 3, fill: "var(--text)", stroke: "var(--surface)" }}
              activeDot={{ r: 5 }}
              connectNulls={false}
              isAnimationActive={false}
            />
          )}
          {!dispersion && (
            <ReferenceLine
              x={now}
              stroke="var(--muted)"
              strokeDasharray="4 4"
              label={{
                value: "maintenant",
                position: "insideTopLeft",
                fill: "var(--muted)",
                fontSize: 10,
              }}
            />
          )}
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}
