import { ForecastChart } from "../components/ForecastChart";
import { State } from "../components/State";
import { number } from "../data";
import type { ForecastView } from "../hooks/useForecastView";

interface DisagreementSectionProps {
  view: ForecastView;
  now: number;
}

export function DisagreementSection({ view, now }: DisagreementSectionProps) {
  const { forecasts, average, max, rows, ids, names, unit, heures } = view;
  return (
    <section
      className="panel dispersion-panel"
      aria-labelledby="dispersion-title"
    >
      <div className="section-heading">
        <h2 id="dispersion-title">Désaccord entre sources</h2>
        <span className="mini-label">DESCRIPTIF</span>
      </div>
      <p className="muted">
        L’écart entre la valeur la plus haute et la plus basse, à chaque heure
        où au moins deux sources sont disponibles. Il ne mesure pas la
        fiabilité.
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
  );
}
