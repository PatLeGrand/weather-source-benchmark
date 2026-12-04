import { ForecastChart } from "../components/ForecastChart";
import { State } from "../components/State";
import { isAccumulation, local, number, sourceColor, unitLabel, utc } from "../data";
import type { ForecastView } from "../hooks/useForecastView";
import type { Resource } from "../hooks/useResource";

interface ForecastSectionProps {
  view: ForecastView;
  places: Resource<"lieux">;
  variables: Resource<"variables">;
  now: number;
}

export function ForecastSection({
  view,
  places,
  variables,
  now,
}: ForecastSectionProps) {
  const {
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
  } = view;
  return (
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
            {variables.data?.find((v) => v.code === variable)?.nom ?? variable}{" "}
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
              ({ source, raison }) => `${names[source] ?? source} (${raison})`,
            )
            .join(" ; ")}
        </p>
      )}
    </section>
  );
}
