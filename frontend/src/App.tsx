import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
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
import { api, mockStore } from "./api";
import {
  chartRows,
  observationHours,
  completeness,
  discardedObservations,
  isAccumulation,
  local,
  number,
  observationSeries,
  observationsMessage,
  relative,
  sourceColor,
  unitLabel,
  utc,
  withObservations,
} from "./data";
import type { ChartRow, ObservationPoint } from "./data";
import type { Endpoints, Source, StatutSource } from "./types";

type Theme = "auto" | "light" | "dark";
function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => {
    try {
      const saved = localStorage.getItem("wsb-theme");
      if (saved === "light" || saved === "dark") return saved;
    } catch {
      /* Stockage facultatif. */
    }
    return "auto";
  });
  useEffect(() => {
    const query = matchMedia("(prefers-color-scheme: dark)");
    const apply = () => {
      document.documentElement.dataset.theme =
        theme === "auto" ? (query.matches ? "dark" : "light") : theme;
    };
    apply();
    query.addEventListener("change", apply);
    try {
      localStorage.setItem("wsb-theme", theme);
    } catch {
      /* Navigation privée. */
    }
    return () => query.removeEventListener("change", apply);
  }, [theme]);
  return {
    theme,
    cycle: () =>
      setTheme(
        theme === "auto" ? "light" : theme === "light" ? "dark" : "auto",
      ),
  };
}
function useResource<K extends keyof Endpoints>(endpoint: K, query = "") {
  const [attempt, setAttempt] = useState(0);
  const key = `${endpoint}?${query}:${attempt}`;
  const [state, setState] = useState<{
    key: string;
    data?: Endpoints[K];
    error?: string;
  }>({ key: "" });
  useEffect(() => {
    const controller = new AbortController();
    void api(endpoint, new URLSearchParams(query), controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setState({ key, data });
      },
      (error) => {
        if (!controller.signal.aborted)
          setState({
            key,
            error:
              error instanceof Error
                ? error.message
                : "Impossible de charger les données.",
          });
      },
    );
    return () => controller.abort();
  }, [endpoint, query, key]);
  return {
    data: state.key === key ? state.data : undefined,
    error: state.key === key ? state.error : undefined,
    retry: () => setAttempt((value) => value + 1),
  };
}
const statusLabels: Record<StatutSource, string> = {
  ok: "À jour",
  retard: "En retard",
  erreur: "Incident",
  inconnu: "Inconnu",
};
function Status({ status, label }: { status: StatutSource; label?: string }) {
  return (
    <span className={`status ${status}`}>
      <span className="dot" />
      {label ?? statusLabels[status]}
    </span>
  );
}
function State({
  error,
  retry,
  empty,
}: {
  error?: string;
  retry?: () => void;
  empty?: string;
}) {
  return (
    <div
      className={`state ${error ? "state-error" : ""}`}
      role={error ? "alert" : "status"}
    >
      {error ?? empty ?? "Chargement des données…"}
      {error && retry && (
        <button className="text-button" onClick={retry}>
          Réessayer
        </button>
      )}
    </div>
  );
}
function SourceCard({ source, now }: { source: Source; now: number }) {
  const complete = completeness(source.completude_24h);
  return (
    <article
      className="source-card"
      style={
        { "--source-color": sourceColor(source.id) } as React.CSSProperties
      }
    >
      <div className="source-top">
        <h3>
          <span className="source-mark" />
          {source.nom}
        </h3>
        <Status status={source.statut} />
      </div>
      <p className="collection">
        Dernière collecte{" "}
        <strong>{relative(source.derniere_collecte, now)}</strong>
      </p>
      {source.derniere_collecte ? (
        <time
          className="collection-time"
          dateTime={source.derniere_collecte}
          title={utc(source.derniere_collecte)}
        >
          {local(source.derniere_collecte, true)}
        </time>
      ) : (
        <span className="collection-time">Heure non disponible</span>
      )}
      <div className="completeness">
        <span>Complétude · 24 h</span>
        <strong>
          {complete === null ? "Non disponible" : `${number(complete)} %`}
        </strong>
      </div>
      <div
        className="progress"
        role="meter"
        aria-label={`Complétude de ${source.nom} sur 24 heures`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={complete ?? undefined}
        aria-valuetext={
          complete === null ? "Non disponible" : `${number(complete)} %`
        }
      >
        <span style={{ width: `${complete ?? 0}%` }} />
      </div>
      <div className="source-bottom">
        <span>
          <strong>{number(source.appels_24h)}</strong> appels / 24 h
        </span>
        <span>
          <strong>{number(source.incidents_24h)}</strong> incident
          {source.incidents_24h === 1 ? "" : "s"} / 24 h
        </span>
      </div>
    </article>
  );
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
function ForecastChart({
  rows,
  ids,
  names,
  unit,
  rain,
  now,
  heures,
  dispersion = false,
  series = [],
}: {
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
}) {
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
export default function App() {
  const { theme, cycle } = useTheme();
  const isMock = useSyncExternalStore(
    mockStore.subscribe,
    mockStore.getSnapshot,
  );
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const interval = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(interval);
  }, []);
  const health = useResource("sante");
  const sources = useResource("sources");
  const places = useResource("lieux");
  const variables = useResource("variables");
  const scores = useResource("scores");
  const [selectedPlace, setSelectedPlace] = useState("");
  const [selectedVariable, setSelectedVariable] = useState("");
  const [heures, setHeures] = useState(48);
  const place =
    selectedPlace ||
    places.data?.find((p) => p.code === "montreal")?.code ||
    places.data?.[0]?.code ||
    "montreal";
  const variable =
    selectedVariable ||
    variables.data?.find((v) => v.code === "temperature_2m")?.code ||
    variables.data?.[0]?.code ||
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
    sources.data?.map((source) => [source.id, source.nom]) ?? [],
  );
  const unit = unitLabel(
    forecasts.data?.unite ??
      variables.data?.find((v) => v.code === variable)?.unite ??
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
  const healthStatus: StatutSource =
    health.data?.statut === "ok"
      ? "ok"
      : health.data?.statut === "retard"
        ? "retard"
        : ["erreur", "error", "ko"].includes(health.data?.statut ?? "")
          ? "erreur"
          : "inconnu";

  return (
    <>
      <a className="skip-link" href="#previsions">
        Aller aux prévisions
      </a>
      <header className="header">
        <div className="header-inner">
          <a className="brand" href="#">
            <span className="brand-icon" aria-hidden="true">
              ⌁
            </span>
            <span>
              weather-source-benchmark<small>OBSERVATOIRE MÉTÉO LOCAL</small>
            </span>
          </a>
          <div className="header-actions">
            {isMock && (
              <span className="demo-badge">Données de démonstration</span>
            )}
            <button
              className="theme-button"
              onClick={cycle}
              aria-label={`Thème ${theme === "auto" ? "automatique" : theme === "light" ? "clair" : "sombre"}. Changer le thème.`}
            >
              <span aria-hidden="true">
                {theme === "dark" ? "☾" : theme === "light" ? "☀" : "◐"}
              </span>
              <span>
                {theme === "auto"
                  ? "Auto"
                  : theme === "light"
                    ? "Clair"
                    : "Sombre"}
              </span>
            </button>
          </div>
        </div>
      </header>
      <main>
        <section className="hero">
          <div>
            <p className="eyebrow">
              <span /> PLUSIEURS SOURCES. UN MÊME CIEL.
            </p>
            <h1>
              Quelle source de prévision colle le mieux à la réalité, ici&nbsp;?
            </h1>
            <p className="hero-description">
              Observons les prévisions côte à côte. Les observations de notre
              station locale permettront bientôt de mesurer leur fiabilité.
            </p>
            <div className="health-line">
              <Status
                status={healthStatus}
                label={
                  health.data
                    ? healthStatus === "ok" && health.data.base
                      ? "Service opérationnel"
                      : health.data.base
                        ? `Service : ${health.data.statut}`
                        : "Base de données indisponible"
                    : "Santé en attente"
                }
              />
              {health.data && (
                <span
                  title={
                    health.data.derniere_collecte
                      ? utc(health.data.derniere_collecte)
                      : undefined
                  }
                >
                  Mis à jour {relative(health.data.derniere_collecte, now)}
                </span>
              )}
            </div>
            {health.error && (
              <State error={health.error} retry={health.retry} />
            )}
          </div>
          <aside className="station-note">
            <span className="station-icon" aria-hidden="true">
              ◉
            </span>
            <div>
              <span className="eyebrow">DU CÔTÉ DU TERRAIN</span>
              <h2>La station se prépare.</h2>
              <p>
                Les prévisions arrivent chaque heure. <br />
                Les observations locales sont à venir.
              </p>
              <span className="pending-label">
                En attente de mise en service
              </span>
            </div>
          </aside>
        </section>

        <section aria-labelledby="sources-title">
          <div className="section-heading">
            <h2 id="sources-title">Les sources en direct</h2>
            <span className="section-meta">
              Collecte horaire · dernières 24 h
            </span>
          </div>
          {sources.data?.length ? (
            <div className="sources-grid">
              {sources.data.map((source) => (
                <SourceCard key={source.id} source={source} now={now} />
              ))}
            </div>
          ) : (
            <State
              error={sources.error}
              retry={sources.retry}
              empty={sources.data ? "Aucune source disponible." : undefined}
            />
          )}
        </section>

        <section
          className="panel forecast-panel"
          id="previsions"
          aria-labelledby="forecast-title"
        >
          <div className="chart-heading">
            <div>
              <p className="eyebrow">REGARDS CROISÉS</p>
              <h2 id="forecast-title">
                {hasObservations
                  ? `${heuresPassees} dernières heures et ${heures} prochaines heures`
                  : `Les prochaines ${heures} heures`}
              </h2>
              <p className="muted">
                Des prévisions différentes, une même fenêtre d’observation.
              </p>
            </div>
            <div className="selectors">
              <label>
                Lieu
                <select
                  value={place}
                  onChange={(event) => setSelectedPlace(event.target.value)}
                  disabled={!places.data?.length}
                >
                  {places.data?.map((item) => (
                    <option key={item.code} value={item.code}>
                      {item.nom}
                    </option>
                  )) ?? <option value={place}>Chargement…</option>}
                </select>
              </label>
              <label>
                Variable
                <select
                  value={variable}
                  onChange={(event) => setSelectedVariable(event.target.value)}
                  disabled={!variables.data?.length}
                >
                  {variables.data?.map((item) => (
                    <option key={item.code} value={item.code}>
                      {item.nom} ({unitLabel(item.unite)})
                    </option>
                  )) ?? <option value={variable}>Chargement…</option>}
                </select>
              </label>
              <label>
                Horizon
                <select
                  value={heures}
                  onChange={(event) => setHeures(Number(event.target.value))}
                >
                  <option value={48}>48 h</option>
                  <option value={72}>72 h</option>
                  <option value={120}>5 jours (120 h)</option>
                </select>
              </label>
            </div>
          </div>
          {places.error && <State error={places.error} retry={places.retry} />}
          {variables.error && (
            <State error={variables.error} retry={variables.retry} />
          )}
          {/* Conteneur live toujours présent ; le bouton est hors de la région live. */}
          <p className="excluded-sources" role="status">
            {observations.error
              ? `Observations indisponibles : ${observations.error}`
              : (observationNote ??
                (discarded > 0
                  ? `${discarded} observation${discarded > 1 ? "s" : ""} écartée${discarded > 1 ? "s" : ""} (contrôle qualité ou avant mise en service).`
                  : ""))}
          </p>
          {observations.error && (
            <button className="text-button" onClick={observations.retry}>
              Réessayer les observations
            </button>
          )}
          {(forecasts.data && rows.length) || hasObservations ? (
            <>
              <div className="chart-unit">
                {variables.data?.find((v) => v.code === variable)?.nom ??
                  variable}{" "}
                <span>({unit})</span>
              </div>
              {flat && (
                <div className="zero-forecast" role="status">
                  {zeroMessage}
                </div>
              )}
              {(!flat || hasObservations) && (
                <ForecastChart
                  rows={rows}
                  ids={ids}
                  names={names}
                  unit={unit}
                  rain={isAccumulation(variable)}
                  now={now}
                  heures={heures}
                  series={series}
                />
              )}
              <div className="chart-footer">
                <ul className="legend" aria-label="Légende des sources">
                  {ids.map((id) => (
                    <li key={id}>
                      <span style={{ background: sourceColor(id) }} />
                      {names[id] ?? id}
                    </li>
                  ))}
                  {hasObservations && (
                    <li>
                      <span style={{ background: "var(--text)", height: 4 }} />
                      Observations (station)
                    </li>
                  )}
                </ul>
                {!flat && rows.length > 0 && (
                  <span className="band-key">
                    <i />
                    Bande min–max entre sources
                  </span>
                )}
              </div>
              <details className="data-details">
                <summary>Consulter les valeurs et les heures UTC</summary>
                <div
                  className="table-scroll"
                  tabIndex={0}
                  role="region"
                  aria-label="Tableau des prévisions avec défilement horizontal"
                >
                  <table>
                    <caption>
                      Prévisions en {unit}. Un tiret indique une valeur absente.
                    </caption>
                    <thead>
                      <tr>
                        <th scope="col">Heure locale / UTC</th>
                        {ids.map((id) => (
                          <th scope="col" key={id}>
                            {names[id] ?? id}
                          </th>
                        ))}
                        {hasObservations && (
                          <th scope="col">Observations (station)</th>
                        )}
                      </tr>
                    </thead>
                    <tbody>
                      {tableRows.map((row) => (
                        <tr key={row.t}>
                          <th scope="row">
                            <time
                              title={utc(row.t)}
                              dateTime={new Date(row.t).toISOString()}
                            >
                              {local(row.t, true)}
                              <small>{utc(row.t)}</small>
                            </time>
                          </th>
                          {ids.map((id) => (
                            <td key={id}>
                              {row.values[id] == null
                                ? "—"
                                : number(row.values[id])}
                            </td>
                          ))}
                          {hasObservations && (
                            <td>
                              {row.observation == null
                                ? "—"
                                : number(row.observation)}
                            </td>
                          )}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            </>
          ) : null}
          {!(forecasts.data && rows.length) && (
            <State
              error={forecasts.error}
              retry={forecasts.retry}
              empty={
                forecasts.data
                  ? "Aucune prévision disponible pour cette sélection."
                  : undefined
              }
            />
          )}
          {!!forecasts.data?.exclues?.length && (
            <p className="excluded-sources">
              Exclues :{" "}
              {forecasts.data.exclues
                .map(
                  ({ source, raison }) =>
                    `${names[source] ?? source} (${raison})`,
                )
                .join(" ; ")}
            </p>
          )}
        </section>

        <div className="insights-grid">
          <section
            className="panel dispersion-panel"
            aria-labelledby="dispersion-title"
          >
            <div className="section-heading">
              <h2 id="dispersion-title">Désaccord entre sources</h2>
              <span className="mini-label">DESCRIPTIF</span>
            </div>
            <p className="muted">
              L’écart entre la valeur la plus haute et la plus basse, à chaque
              heure où au moins deux sources sont disponibles. Il ne mesure pas
              la fiabilité.
            </p>
            {forecasts.data && average !== null && max !== null ? (
              <>
                <div className="spread-stats">
                  <div>
                    <span>Écart moyen</span>
                    <strong>
                      {number(average)} <small>{unit}</small>
                    </strong>
                  </div>
                  <div>
                    <span>Écart max</span>
                    <strong>
                      {number(max)} <small>{unit}</small>
                    </strong>
                  </div>
                  <span className="window-label">Sur la fenêtre affichée</span>
                </div>
                <ForecastChart
                  rows={rows}
                  ids={ids}
                  names={names}
                  unit={unit}
                  rain={false}
                  now={now}
                  heures={heures}
                  dispersion
                />
              </>
            ) : (
              <State
                error={forecasts.error}
                retry={forecasts.retry}
                empty={
                  forecasts.data
                    ? "Deux sources avec des valeurs à la même heure sont nécessaires."
                    : undefined
                }
              />
            )}
          </section>
          <section
            className="panel scores-panel"
            aria-labelledby="scores-title"
          >
            <div className="section-heading">
              <h2 id="scores-title">Scores de fiabilité</h2>
              <span className="lock-icon" aria-hidden="true">
                ◷
              </span>
            </div>
            <div className="waiting-box">
              <span className="pending-label">STATION À VENIR</span>
              <h3>En attente des observations de la station</h3>
              {scores.data ? (
                <>
                  <p>
                    {scores.data.raison.charAt(0).toUpperCase() +
                      scores.data.raison.slice(1)}
                  </p>
                  <span className="pairs">
                    {number(scores.data.paires)} paire
                    {scores.data.paires === 1 ? "" : "s"} prévision /
                    observation disponible{scores.data.paires === 1 ? "" : "s"}
                  </span>
                </>
              ) : (
                <State error={scores.error} retry={scores.retry} />
              )}
            </div>
            <h4>Comment la fiabilité sera mesurée</h4>
            <ol className="method">
              <li>Apparier prévision et observation à la même heure UTC.</li>
              <li>
                Calculer MAE / RMSE par source, lieu, variable et échéance.
              </li>
              <li>
                Accompagner les résultats d’un intervalle de confiance par
                bootstrap.
              </li>
            </ol>
          </section>
        </div>

        <section className="pipeline-section" aria-labelledby="pipeline-title">
          <div className="section-heading">
            <h2 id="pipeline-title">De la donnée à la confiance</h2>
            <span className="section-meta">
              Un parcours traçable, étape par étape
            </span>
          </div>
          <ol className="pipeline">
            {[
              {
                label: "Station",
                detail: "Observations locales",
                done: false,
                icon: "◉",
              },
              {
                label: "Sources de prévision",
                detail: sources.data?.length
                  ? `${sources.data.length} sources · collecte horaire`
                  : "Collecte horaire",
                done: true,
                icon: "≋",
              },
              {
                label: "Archive brute",
                detail: "Conservée, immuable",
                done: true,
                icon: "▤",
              },
              {
                label: "Contrôle qualité",
                detail: "Validation des données",
                done: true,
                icon: "✓",
              },
              {
                label: "Appariement",
                detail: "Alignement en UTC",
                done: true,
                icon: "⇄",
              },
              {
                label: "Scores",
                detail: "Fiabilité et incertitude",
                done: false,
                icon: "▥",
              },
            ].map((step) => (
              <li key={step.label} className={step.done ? "done" : "pending"}>
                <span className="pipeline-icon" aria-hidden="true">
                  {step.icon}
                </span>
                <strong>{step.label}</strong>
                <span>{step.detail}</span>
                <small>{step.done ? "En place" : "À venir"}</small>
              </li>
            ))}
          </ol>
          <p className="pipeline-note">
            La station et les sources de prévision alimentent l’archive. La
            comparaison attend les premières observations locales.
          </p>
        </section>
      </main>
      <footer>
        <span className="footer-brand">weather-source-benchmark</span>
        <p>
          Toutes les données sont horodatées en UTC ; affichage en heure locale.
        </p>
        <span>Observer. Comparer. Comprendre.</span>
      </footer>
    </>
  );
}
