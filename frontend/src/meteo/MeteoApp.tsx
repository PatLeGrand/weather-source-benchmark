import { useState, useSyncExternalStore } from "react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { mockStore } from "../api";
import { useResource } from "../hooks/useResource";
import { useTheme } from "../hooks/useTheme";
import type { Decision, PointMeteo, VariableMeteo } from "../types";
import {
  BANDEAU_VENT,
  MENTION_A_PART,
  MENTION_MEDIANE,
  VARIABLES_AUTORISEES,
  formatCandidat,
  formatDateHeureToronto,
  formatHeureToronto,
  formatJourToronto,
  formatUnit,
  formatValue,
  isWindVariable,
  pointLabel,
  variableLabel,
} from "./labels";

function PourquoiPanel({
  point,
  decision,
  unite,
  onClose,
}: {
  point: PointMeteo;
  decision: Decision | undefined;
  unite: string;
  onClose: () => void;
}) {
  const label = pointLabel(point, decision);
  const candidats = decision
    ? decision.candidats.map((c) => formatCandidat(c, decision, unite))
    : [];
  const scoreColLabel = candidats[0]?.scoreLabel ?? "MAE";

  return (
    <div
      className="meteo-why"
      role="region"
      aria-label={`Détail de fiabilité pour ${formatDateHeureToronto(point.t)}`}
    >
      <div className="meteo-why-head">
        <span className="meteo-why-title">
          {formatJourToronto(point.t)} · {formatHeureToronto(point.t)} —{" "}
          {formatValue(point.v, unite)} (échéance {point.lead_bin} h)
        </span>
        <button type="button" className="meteo-btn" onClick={onClose}>
          Fermer
        </button>
      </div>
      <p>
        <strong>{label}</strong>
      </p>
      {point.sources.length > 0 && (
        <p className="muted">
          Sources affichées : {point.sources.join(", ")}
        </p>
      )}
      {decision ? (
        <>
          <p className="muted">
            Décision ({decision.fenetre}, tranche {decision.lead_bin} h) :{" "}
            {decision.motif}
            {decision.expiree && (
              <>
                {" "}
                <span className="meteo-badge-expiree">décision expirée</span>
              </>
            )}
          </p>
          {candidats.length > 0 ? (
            <div className="meteo-candidats-wrap">
              <table className="meteo-candidats">
                <thead>
                  <tr>
                    <th scope="col">Source</th>
                    <th scope="col">{scoreColLabel}</th>
                    <th scope="col">IC 95 %</th>
                    <th scope="col">P(meilleur)</th>
                    <th scope="col">N</th>
                  </tr>
                </thead>
                <tbody>
                  {candidats.map((c) => (
                    <tr key={c.source}>
                      <th scope="row">{c.source}</th>
                      <td>{c.scoreValue}</td>
                      <td>{c.icText}</td>
                      <td>{c.pMeilleurText}</td>
                      <td>{c.n}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="muted">Aucun candidat évalué pour cette tranche.</p>
          )}
        </>
      ) : (
        <p className="muted">
          Aucune décision de sélection disponible pour la tranche{" "}
          {point.lead_bin} h.
        </p>
      )}
    </div>
  );
}

function VariableChart({
  variable,
}: {
  variable: VariableMeteo;
}) {
  const isRain = variable.variable === "precipitation_1h";
  const data = variable.points.map((p) => ({
    t: p.t,
    heure: formatHeureToronto(p.t),
    v: p.v,
  }));
  const unite = formatUnit(variable.unite);

  return (
    <div className="meteo-chart" aria-hidden="true">
      <ResponsiveContainer width="100%" height="100%">
        {isRain ? (
          <BarChart data={data} margin={{ top: 6, right: 8, left: -18, bottom: 0 }}>
            <XAxis
              dataKey="heure"
              tick={{ fontSize: 10 }}
              interval="preserveStartEnd"
              minTickGap={28}
            />
            <YAxis tick={{ fontSize: 10 }} width={40} />
            <Tooltip
              formatter={(val: number) => [formatValue(val, variable.unite), "Pluie"]}
              labelFormatter={(_, payload) => {
                const iso = payload?.[0]?.payload?.t as string | undefined;
                return iso ? formatDateHeureToronto(iso) : "";
              }}
            />
            <Bar dataKey="v" fill="var(--accent)" radius={[3, 3, 0, 0]} />
          </BarChart>
        ) : (
          <AreaChart data={data} margin={{ top: 6, right: 8, left: -18, bottom: 0 }}>
            <XAxis
              dataKey="heure"
              tick={{ fontSize: 10 }}
              interval="preserveStartEnd"
              minTickGap={28}
            />
            <YAxis
              tick={{ fontSize: 10 }}
              width={40}
              unit={unite === "°C" || unite === "%" ? unite : ""}
            />
            <Tooltip
              formatter={(val: number) => [
                formatValue(val, variable.unite),
                variableLabel(variable.variable),
              ]}
              labelFormatter={(_, payload) => {
                const iso = payload?.[0]?.payload?.t as string | undefined;
                return iso ? formatDateHeureToronto(iso) : "";
              }}
            />
            <Area
              type="monotone"
              dataKey="v"
              stroke="var(--accent)"
              fill="var(--accent-soft)"
              strokeWidth={2}
              dot={false}
            />
          </AreaChart>
        )}
      </ResponsiveContainer>
    </div>
  );
}

function VariableCard({ variable }: { variable: VariableMeteo }) {
  const [selectedT, setSelectedT] = useState<string | null>(null);
  const first = variable.points[0];
  const selectedPoint =
    selectedT !== null
      ? variable.points.find((p) => p.t === selectedT)
      : undefined;
  const headingId = `var-${variable.variable}`;

  return (
    <section
      id={headingId}
      className="meteo-card"
      aria-labelledby={`${headingId}-title`}
    >
      <div className="meteo-card-head">
        <h2 id={`${headingId}-title`}>{variableLabel(variable.variable)}</h2>
        {first && (
          <span className="meteo-current-val">
            {formatValue(first.v, variable.unite)}
          </span>
        )}
      </div>

      {isWindVariable(variable.variable) && (
        <p className="meteo-wind-banner" role="note">
          {BANDEAU_VENT}
        </p>
      )}

      {variable.points.length === 0 ? (
        <p className="muted">
          Aucune prévision disponible pour cette variable.
        </p>
      ) : (
        <>
          {first && (
            <p className={`meteo-mode-pill mode-${first.mode}`}>
              {pointLabel(first, variable.decisions[first.lead_bin])}
            </p>
          )}
          <VariableChart variable={variable} />
          <div
            className="meteo-hours-strip"
            role="list"
            aria-label={`Prochaines heures — ${variableLabel(variable.variable)}`}
          >
            {variable.points.map((point) => {
              const isSelected = selectedPoint?.t === point.t;
              const day = formatJourToronto(point.t);
              const hour = formatHeureToronto(point.t);
              return (
                <button
                  key={point.t}
                  type="button"
                  role="listitem"
                  className="meteo-hour-btn"
                  aria-pressed={isSelected}
                  aria-label={`${day} ${hour} : ${formatValue(point.v, variable.unite)}. Appuyer pour voir le détail de fiabilité.`}
                  onClick={() =>
                    setSelectedT((cur) => (cur === point.t ? null : point.t))
                  }
                >
                  <span className="meteo-hour-day">{day}</span>
                  <span className="meteo-hour-time">{hour}</span>
                  <span className="meteo-hour-val">
                    {formatValue(point.v, variable.unite)}
                  </span>
                  <span
                    className={`meteo-hour-dot mode-${point.mode}`}
                    aria-hidden="true"
                  />
                </button>
              );
            })}
          </div>
          {selectedPoint && (
            <PourquoiPanel
              point={selectedPoint}
              decision={variable.decisions[selectedPoint.lead_bin]}
              unite={variable.unite}
              onClose={() => setSelectedT(null)}
            />
          )}
        </>
      )}

      {variable.exclues.length > 0 && (
        <p className="muted">
          Sources exclues :{" "}
          {variable.exclues
            .map((e) => `${e.source} (${e.raison})`)
            .join(", ")}
          .
        </p>
      )}
    </section>
  );
}

function AutresSourcesSection({
  variables,
}: {
  variables: VariableMeteo[];
}) {
  const avecAPart = variables.filter((v) => v.a_part.length > 0);
  if (avecAPart.length === 0) return null;

  return (
    <section
      id="autres-sources"
      className="meteo-card meteo-apart"
      aria-labelledby="autres-sources-title"
    >
      <h2 id="autres-sources-title">Autres sources (non classées)</h2>
      <p className="muted" role="note">
        {MENTION_A_PART} Elles ne sont jamais mêlées aux prévisions composées ni
        à la médiane.
      </p>
      {avecAPart.map((v) => (
        <div key={v.variable} className="meteo-apart-group">
          <h3>{variableLabel(v.variable)}</h3>
          {v.a_part.map((serie) => (
            <div key={serie.source} className="meteo-apart-serie">
              <div className="meteo-apart-head">
                <strong>{serie.source}</strong>
                <span className="muted">
                  Collecté le {formatDateHeureToronto(serie.collecte_le)}
                </span>
              </div>
              {serie.points.length === 0 ? (
                <p className="muted">Aucun point disponible.</p>
              ) : (
                <div className="meteo-apart-points">
                  {serie.points.slice(0, 12).map((pt) => (
                    <div key={pt.t} className="meteo-apart-chip">
                      <span className="muted">
                        {formatHeureToronto(pt.t)}
                      </span>
                      <strong>{formatValue(pt.v, v.unite)}</strong>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
        </div>
      ))}
    </section>
  );
}

export default function MeteoApp() {
  const { theme, cycle } = useTheme();
  const usingMock = useSyncExternalStore(
    mockStore.subscribe,
    mockStore.getSnapshot,
  );
  const meteo = useResource("meteo", "lieu=sta-01&heures=48");

  const visibleVariables = (meteo.data?.variables ?? []).filter((v) =>
    VARIABLES_AUTORISEES.has(v.variable),
  );
  const hasAnyData = visibleVariables.some(
    (v) => v.points.length > 0 || v.a_part.length > 0,
  );

  return (
    <div className="meteo-page">
      <a className="skip-link" href="#contenu-meteo">
        Aller au contenu principal
      </a>

      <header className="meteo-header">
        <div className="meteo-header-inner">
          <div className="meteo-title-block">
            <h1>Météo à la station du Cégep de Sorel-Tracy</h1>
            <p className="meteo-meta">
              {meteo.data
                ? `sta-01 · Prochaines 48 h · Générée le ${formatDateHeureToronto(meteo.data.genere_le)} (America/Toronto)`
                : "sta-01 · Prochaines 48 h · Heure de Montréal (America/Toronto)"}
            </p>
          </div>
          <div className="meteo-actions">
            {usingMock && (
              <span className="demo-badge">Données de démonstration</span>
            )}
            <button
              type="button"
              className="meteo-btn"
              onClick={meteo.retry}
              aria-label="Actualiser les prévisions météo"
            >
              Actualiser
            </button>
            <button
              type="button"
              className="meteo-btn"
              onClick={cycle}
              aria-label={
                theme === "dark"
                  ? "Passer en thème clair"
                  : "Passer en thème sombre"
              }
            >
              {theme === "dark" ? "Clair" : "Sombre"}
            </button>
          </div>
        </div>
      </header>

      <main id="contenu-meteo" className="meteo-main">
        <p className="meteo-notice" role="note">
          {MENTION_MEDIANE} Appuyez sur une heure pour consulter les scores et
          intervalles de confiance à 95 % qui justifient la source affichée.
        </p>

        {meteo.error ? (
          <div className="meteo-state" role="alert">
            <p>{meteo.error}</p>
            <button type="button" className="meteo-btn" onClick={meteo.retry}>
              Réessayer
            </button>
          </div>
        ) : !meteo.data ? (
          <div className="meteo-state" role="status">
            <p>Chargement des prévisions météo…</p>
          </div>
        ) : !hasAnyData ? (
          <div className="meteo-state" role="status">
            <p>Aucune donnée météo disponible pour le moment.</p>
          </div>
        ) : (
          <>
            <nav className="meteo-nav" aria-label="Accès rapide aux variables">
              {visibleVariables.map((v) => (
                <a key={v.variable} href={`#var-${v.variable}`}>
                  {variableLabel(v.variable)}
                </a>
              ))}
              {visibleVariables.some((v) => v.a_part.length > 0) && (
                <a href="#autres-sources">Autres sources</a>
              )}
            </nav>

            {visibleVariables.map((v) => (
              <VariableCard key={v.variable} variable={v} />
            ))}

            <AutresSourcesSection variables={visibleVariables} />
          </>
        )}
      </main>

      <footer className="meteo-footer">
        <div className="meteo-footer-inner">
          <p>
            Heures affichées dans le fuseau America/Toronto (données API en
            UTC). <a href="/">Tableau de bord complet</a>
          </p>
          <ul className="meteo-attributions" aria-label="Attributions des sources météo">
            <li>
              <a
                href="https://open-meteo.com/"
                target="_blank"
                rel="noopener noreferrer"
              >
                Weather data by Open-Meteo.com
              </a>
            </li>
            <li>
              <a
                href="https://www.weatherapi.com/"
                target="_blank"
                rel="noopener noreferrer"
              >
                Powered by WeatherAPI.com
              </a>
            </li>
            <li>
              Données complémentaires :{" "}
              <a
                href="https://openweathermap.org/"
                target="_blank"
                rel="noopener noreferrer"
              >
                OpenWeatherMap
              </a>{" "}
              (ODbL)
            </li>
            <li>Data Source: Environment and Climate Change Canada</li>
          </ul>
        </div>
      </footer>
    </div>
  );
}
