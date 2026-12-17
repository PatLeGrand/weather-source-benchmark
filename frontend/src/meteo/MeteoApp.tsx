import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { mockStore } from "../api";
import { useResource } from "../hooks/useResource";
import { useTheme } from "../hooks/useTheme";
import {
  etatStation,
  fmtNombre,
  texteFraicheur,
  type EtatStation,
} from "./points";
import { VueQuiCroire, VueSemaine } from "./vues";
import type { Decision, PointMeteo, VariableMeteo } from "../types";
import {
  BANDEAU_VENT,
  MENTION_A_PART,
  MENTION_MEDIANE,
  TIMEZONE_METEO,
  VARIABLES_AUTORISEES,
  formatCandidat,
  formatDateHeureToronto,
  formatHeureToronto,
  formatJourToronto,
  formatNumber,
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

/* ---------- Style « Points » : graphiques et en-tête en matrice de points ---------- */

function dot(x: number, y: number, r: number): string {
  return `M${(x - r).toFixed(1)} ${y.toFixed(1)}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0`;
}

const fmtHeureNum = new Intl.DateTimeFormat("fr-CA", {
  timeZone: TIMEZONE_METEO,
  hour: "numeric",
  hourCycle: "h23",
});
const fmtJourCourt = new Intl.DateTimeFormat("fr-CA", {
  timeZone: TIMEZONE_METEO,
  weekday: "short",
});

function heureLocale(iso: string): number {
  return Number.parseInt(fmtHeureNum.format(new Date(iso)), 10) % 24;
}

/** Entier sans « -0 », signe « - » (présent dans la police Doto). */
function fmtEntier(v: number): string {
  const r = Math.round(v);
  return r === 0 ? "0" : `${r < 0 ? "-" : ""}${Math.abs(r)}`;
}

function DotChart({
  variable,
  selectedT,
  onSelect,
}: {
  variable: VariableMeteo;
  selectedT: string | null;
  onSelect: (t: string) => void;
}) {
  const pts = variable.points;
  if (pts.length === 0) return null;
  const isRain = variable.variable === "precipitation_1h";
  const vs = pts.map((p) => p.v);
  let lo = Math.min(...vs);
  let hi = Math.max(...vs);
  if (isRain) {
    lo = 0;
    hi = Math.max(hi, 1);
  }
  if (hi - lo < 1e-9) hi = lo + 1;
  const ROWS = 12;
  const STEP = 7;
  const W = pts.length * STEP;
  const H = ROWS * STEP;
  let faint = "";
  let col = "";
  let mid = "";
  let lit = "";
  let sel = "";
  pts.forEach((p, i) => {
    const x = STEP / 2 + i * STEP;
    const level = isRain
      ? p.v <= 0
        ? 0
        : Math.max(1, Math.round(((p.v - lo) / (hi - lo)) * ROWS))
      : Math.round(((p.v - lo) / (hi - lo)) * (ROWS - 1)) + 1;
    const choisi = p.t === selectedT;
    for (let r = 0; r < ROWS; r++) {
      const y = H - STEP / 2 - r * STEP;
      const sommet = r === level - 1;
      if (r < level && (isRain || sommet)) {
        const d = dot(x, y, sommet ? (choisi ? 3.2 : 2.7) : 2.3);
        if (choisi) sel += d;
        else if (p.mode === "source_retenue") lit += d;
        else mid += d;
      } else if (r < level) {
        col += dot(x, y, 1.5);
      } else {
        faint += dot(x, y, 1);
      }
    }
  });
  const jours = pts
    .map((p, i) => ({ p, i }))
    .filter(({ p, i }) => i > 0 && heureLocale(p.t) === 0);
  const jourLabels = jours.filter(({ i }) => i / pts.length > 0.12);
  const unite = formatUnit(variable.unite);
  return (
    <div className="meteo-dots">
      <div className="meteo-dots-echelle" aria-hidden="true">
        <span>
          {isRain
            ? `jusqu'à ${formatValue(Math.max(...vs), variable.unite)} par heure`
            : `de ${formatValue(lo, variable.unite)} à ${formatValue(hi, variable.unite)}`}
        </span>
        <span>{pts.length} heures</span>
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="meteo-dots-svg"
        aria-hidden="true"
      >
        {jours.map(({ i }) => (
          <rect key={i} x={i * STEP - 0.5} y={0} width={1} height={H} fill="var(--dot-eteint)" />
        ))}
        {pts.map((p, i) =>
          p.t === selectedT ? (
            <rect key={p.t} x={i * STEP} y={0} width={STEP} height={H} rx={STEP / 2} fill="var(--dot-surligne)" />
          ) : null,
        )}
        <path d={faint} fill="var(--dot-eteint)" />
        <path d={col} fill="var(--dot-colonne)" />
        <path d={mid} fill="var(--dot-median)" />
        <path d={lit} fill="var(--dot-allume)" />
        <path d={sel} fill="var(--dot-allume)" />
        {pts.map((p, i) => (
          <rect
            key={p.t}
            x={i * STEP}
            y={0}
            width={STEP}
            height={H}
            fill="transparent"
            style={{ cursor: "pointer" }}
            onClick={() => onSelect(p.t)}
          >
            <title>
              {formatJourToronto(p.t)} {formatHeureToronto(p.t)} : {formatValue(p.v, variable.unite)}
            </title>
          </rect>
        ))}
      </svg>
      <div className="meteo-dots-jours" aria-hidden="true">
        <span style={{ left: 0 }}>Maint.</span>
        {jourLabels.map(({ p, i }) => (
          <span key={p.t} style={{ left: `${((i * STEP) / W) * 100}%` }}>
            {fmtJourCourt.format(new Date(p.t))}
          </span>
        ))}
      </div>
      <p className="meteo-dots-legende">
        <span className="meteo-hour-dot mode-source_retenue" /> source retenue
        <span className="meteo-dots-gris" /> médiane
        {unite ? ` · ${unite}` : ""}
      </p>
    </div>
  );
}

const HALOS: Record<string, string> = {
  neige: "#5FB2FF",
  pluie: "#2FC1A8",
  soleil: "#E0315A",
};

function Maintenant({
  variables,
  station,
  nomStation,
}: {
  variables: VariableMeteo[];
  station: EtatStation;
  nomStation: string | null;
}) {
  const premier = (v: string) =>
    variables.find((x) => x.variable === v)?.points[0];
  const t = premier("temperature_2m");
  const pr = premier("precipitation_1h");
  if (!t) return null;
  const h = heureLocale(t.t);
  const cond = pr
    ? pr.v > 0.1
      ? t.v <= 0
        ? "neige"
        : "pluie"
      : h >= 6 && h <= 19
        ? "soleil"
        : "nuit"
    : null;
  const libelle =
    cond === "neige"
      ? "Neige"
      : cond === "pluie"
        ? "Pluie"
        : cond === "soleil"
          ? "Temps sec"
          : cond === "nuit"
            ? "Nuit sèche"
            : "";
  const halo = cond ? HALOS[cond] : undefined;
  const tuiles = [
    ["wind_speed_10m", "Vent"],
    ["wind_gusts_10m", "Rafales"],
    ["relative_humidity_2m", "Humidité"],
    ["precipitation_1h", cond === "neige" ? "Neige" : "Pluie"],
  ] as const;
  return (
    <section className="meteo-maintenant" aria-label="Maintenant">
      {halo && (
        <div
          className="meteo-halo"
          style={{ background: `radial-gradient(closest-side, ${halo}, transparent)` }}
        />
      )}
      <div className="meteo-maintenant-tete">
        <span>Sorel-Tracy</span>
        <span>
          {formatJourToronto(t.t)} · {formatHeureToronto(t.t)}
        </span>
      </div>
      <p className="meteo-station" role="status">
        <span
          className={station.enLigne ? "meteo-station-point" : "meteo-station-point meteo-station-hors"}
          aria-hidden="true"
        />
        {texteFraicheur(station)}
        {nomStation ? ` · ${nomStation}` : ""}
      </p>
      <div className="meteo-grande-temp">{fmtEntier(t.v)}°</div>
      <div className="meteo-maintenant-mot">
        <span>{libelle}</span>
        <span className="meteo-maintenant-mesure">
          {station.enLigne && station.mesure != null
            ? `mesuré ${fmtNombre(station.mesure)}°${station.mesureLe ? ` à ${formatHeureToronto(station.mesureLe)}` : ""}`
            : "prévu"}
        </span>
      </div>
      <div className="meteo-maintenant-mot">
        <span className="meteo-maintenant-mode">
          <span className={`meteo-hour-dot mode-${t.mode}`} aria-hidden="true" />
          {t.mode === "source_retenue"
            ? "source retenue"
            : t.mode === "mediane_indiscernables"
              ? "égalité · médiane"
              : "pas encore évaluée"}
        </span>
      </div>
      <div className="meteo-tuiles">
        {tuiles.map(([code, label]) => {
          const v = variables.find((x) => x.variable === code);
          const p = v?.points[0];
          return (
            <a key={code} href={`#previsions:${code}`} className="meteo-tuile">
              <span className="meteo-tuile-tete">
                {label}
                {p && (
                  <span className={`meteo-hour-dot mode-${p.mode}`} aria-hidden="true" />
                )}
              </span>
              <span className="meteo-tuile-v">
                <span className="meteo-doto">
                  {p
                    ? code === "precipitation_1h"
                      ? formatNumber(p.v, 1)
                      : fmtEntier(p.v)
                    : "–"}
                </span>{" "}
                <span className="meteo-tuile-u">{v ? formatUnit(v.unite) : ""}</span>
              </span>
            </a>
          );
        })}
      </div>
    </section>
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
          <span
            className="meteo-current-val"
            aria-label={formatValue(first.v, variable.unite)}
          >
            {formatNumber(first.v, 1).replace("−", "-")}
            <span className="meteo-current-unit">
              {formatUnit(variable.unite)}
            </span>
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
          <DotChart
            variable={variable}
            selectedT={selectedPoint?.t ?? null}
            onSelect={(t) => setSelectedT((cur) => (cur === t ? null : t))}
          />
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

type Vue = "maintenant" | "previsions" | "semaine" | "qui-croire";
const VUES: { id: Vue; label: string }[] = [
  { id: "maintenant", label: "Maintenant" },
  { id: "previsions", label: "48 h" },
  { id: "semaine", label: "7 jours" },
  { id: "qui-croire", label: "Qui croire ?" },
];
/** Anciens liens : `#sources` mène à « Qui croire ? ». */
const ALIAS: Record<string, Vue> = { sources: "qui-croire" };

/** Lit `#vue` ou `#previsions:variable` ; un autre ancrage ne change pas la vue. */
function lireHash(): { vue: Vue; variable: string | null } | null {
  const [brut, variable] = window.location.hash.replace(/^#/, "").split(":");
  if (brut === "" || brut === undefined) return { vue: "maintenant", variable: null };
  const vue = ALIAS[brut] ?? brut;
  if (!VUES.some((v) => v.id === vue)) return null;
  return { vue: vue as Vue, variable: variable ?? null };
}

function useVue() {
  const [etat, setEtat] = useState(
    () => lireHash() ?? { vue: "maintenant" as Vue, variable: null },
  );
  useEffect(() => {
    const f = () => {
      const h = lireHash();
      if (h) {
        setEtat(h);
        window.scrollTo?.(0, 0);
      }
    };
    window.addEventListener("hashchange", f);
    return () => window.removeEventListener("hashchange", f);
  }, []);
  return etat;
}

function useMaintenant(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 60_000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

const LIBELLES_THEME = { auto: "Auto", light: "Clair", dark: "Sombre" } as const;
const HEURES_PREVISIONS = 49;

export default function MeteoApp() {
  const { theme, cycle } = useTheme();
  const { vue, variable } = useVue();
  const now = useMaintenant();
  const usingMock = useSyncExternalStore(
    mockStore.subscribe,
    mockStore.getSnapshot,
  );
  // 168 h pour la vue 7 jours ; les vues horaires n'en montrent que 48.
  const meteo = useResource("meteo", "lieu=sta-01&heures=168");
  const obs = useResource(
    "observations",
    "lieu=sta-01&variable=temperature_2m&heures=6",
  );
  const selections = useResource("selections", "fenetre=90j");
  const station = useMemo(() => etatStation(obs.data, now), [obs.data, now]);

  const visibleVariables = (meteo.data?.variables ?? []).filter((v) =>
    VARIABLES_AUTORISEES.has(v.variable),
  );
  const variables48 = visibleVariables.map((v) => ({
    ...v,
    points: v.points.slice(0, HEURES_PREVISIONS),
  }));
  const hasAnyData = visibleVariables.some(
    (v) => v.points.length > 0 || v.a_part.length > 0,
  );
  const avecPoints = variables48.filter((v) => v.points.length > 0);
  const choisie =
    avecPoints.find((v) => v.variable === variable) ?? avecPoints[0];

  let contenu;
  if (meteo.error)
    contenu = (
      <div className="meteo-state" role="alert">
        <p>{meteo.error}</p>
        <button type="button" className="meteo-btn" onClick={meteo.retry}>
          Réessayer
        </button>
      </div>
    );
  else if (!meteo.data)
    contenu = (
      <div className="meteo-state" role="status">
        <p>Chargement des prévisions météo…</p>
      </div>
    );
  else if (!hasAnyData)
    contenu = (
      <div className="meteo-state" role="status">
        <p>Aucune donnée météo disponible pour le moment.</p>
      </div>
    );
  else if (vue === "previsions")
    contenu = (
      <>
        <nav className="meteo-nav" aria-label="Choisir une variable">
          {avecPoints.map((v) => (
            <a
              key={v.variable}
              href={`#previsions:${v.variable}`}
              aria-current={v === choisie ? "true" : undefined}
            >
              {variableLabel(v.variable)}
            </a>
          ))}
        </nav>
        {choisie ? (
          <VariableCard key={choisie.variable} variable={choisie} />
        ) : (
          <div className="meteo-state" role="status">
            <p>Aucune prévision disponible.</p>
          </div>
        )}
        <p className="meteo-notice" role="note">
          {MENTION_MEDIANE} Appuyez sur une heure pour consulter les scores et
          intervalles de confiance à 95 % qui justifient la source affichée.
        </p>
      </>
    );
  else if (vue === "semaine") contenu = <VueSemaine meteo={meteo.data} now={now} />;
  else if (vue === "qui-croire")
    contenu = (
      <>
        <VueQuiCroire meteo={meteo.data} selections={selections.data} />
        <p className="meteo-notice" role="note">
          {MENTION_MEDIANE} Un pourcentage n'est affiché que pour une source
          avec son intervalle de confiance à 95 % : retenue, ou seulement en tête
          d'une égalité (au moins 50 % de chances, écart non concluant).
        </p>
        <AutresSourcesSection variables={variables48} />
        {visibleVariables.some((v) => v.exclues.length > 0) && (
          <section className="meteo-card" aria-label="Sources exclues">
            <h2 className="meteo-card-titre">Sources exclues</h2>
            {visibleVariables
              .filter((v) => v.exclues.length > 0)
              .map((v) => (
                <p key={v.variable} className="muted">
                  {variableLabel(v.variable)} :{" "}
                  {v.exclues.map((e) => `${e.source} (${e.raison})`).join(", ")}
                </p>
              ))}
          </section>
        )}
      </>
    );
  else
    contenu = (
      <>
        <Maintenant
          variables={variables48}
          station={station}
          nomStation={obs.data?.station ?? null}
        />
        <a className="meteo-lien-vue" href="#previsions">
          Voir les prochaines 48 heures →
        </a>
      </>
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
              aria-label={`Thème : ${LIBELLES_THEME[theme]}. Changer le thème.`}
            >
              {LIBELLES_THEME[theme]}
            </button>
          </div>
        </div>
      </header>

      <main id="contenu-meteo" className="meteo-main">
        {contenu}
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

      <nav className="meteo-vues" aria-label="Vues">
        {VUES.map((v) => (
          <a
            key={v.id}
            href={`#${v.id}`}
            aria-current={vue === v.id ? "page" : undefined}
          >
            {v.label}
          </a>
        ))}
      </nav>
    </div>
  );
}
