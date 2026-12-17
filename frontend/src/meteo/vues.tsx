/** Vues « 7 jours » et « Qui croire ? » de l'appli météo (style Points). */
import { useMemo } from "react";
import type { Meteo, Selections } from "../types";
import { State } from "../ui/State";
import { formatUnit } from "./labels";
import {
  TIRET,
  VARIABLES_SOURCES,
  dot,
  fenetreJours,
  fmtEntier,
  fmtNombre,
  fmtPourcent,
  ligneSource,
  matrice,
  nomLisible,
  plageDates,
  semaine,
  type LigneSource,
} from "./points";

function degres(v: number): string {
  return Number.isFinite(v) ? `${fmtEntier(v)}°` : TIRET;
}

/* ---------- 7 jours ---------- */

export function VueSemaine({ meteo, now }: { meteo: Meteo; now: Date }) {
  const jours = useMemo(() => semaine(meteo, now), [meteo, now]);
  if (!jours.length)
    return (
      <State
        variant="points"
        empty="Aucune prévision de température pour les prochains jours."
      />
    );
  const lo = Math.floor(Math.min(...jours.map((j) => j.minSources)));
  const hi = Math.ceil(Math.max(...jours.map((j) => j.maxSources)));
  const N = 23;
  const pas = Math.max(1, hi - lo) / (N - 1);
  const X = (t: number) => 4 + ((t - lo) / (pas * (N - 1))) * 192;
  const etape = [10, 5, 2, 1].find((e) => Math.floor(hi / e) - Math.ceil(lo / e) >= 2) ?? 1;
  const reperes: number[] = [];
  for (let v = Math.ceil(lo / etape) * etape; v <= hi; v += etape) reperes.push(v);
  return (
    <section className="meteo-vue" aria-label="7 jours">
      <div className="meteo-vue-tete">
        <span>Sorel-Tracy</span>
        <span>{plageDates(jours)}</span>
      </div>
      <h2 className="meteo-vue-titre">{jours.length} jours</h2>
      <p className="meteo-vue-sous">
        Min et max par jour en heure locale. Points pâles : les sources hésitent.
      </p>
      <div className="meteo-card meteo-semaine">
        {jours.map((j) => {
          let pale = "";
          let moyen = "";
          let vif = "";
          for (let k = 0; k < N; k++) {
            const t = lo + k * pas;
            const x = 4 + (k * 192) / (N - 1);
            if (t >= j.min - pas / 2 && t <= j.max + pas / 2) vif += dot(x, 8, 3.4);
            else if (t >= j.minSources - pas / 2 && t <= j.maxSources + pas / 2) moyen += dot(x, 8, 2.8);
            else pale += dot(x, 8, 1.6);
          }
          const pr = j.precipMm;
          const aPrecip = pr != null && pr > 0;
          return (
            <div key={j.cle} className="meteo-jour">
              <span className="meteo-jour-nom">
                <span className={j.estAujourdhui ? "meteo-jour-auj" : undefined}>
                  {j.estAujourdhui ? "Auj." : j.jourSemaine}
                </span>
                <strong>{j.numero}</strong>
              </span>
              <svg
                viewBox="0 0 200 16"
                role="img"
                aria-label={`De ${degres(j.min)} à ${degres(j.max)}, les sources disent ${degres(j.minSources)} à ${degres(j.maxSources)}`}
              >
                <path d={pale} fill="var(--dot-eteint)" />
                <path d={moyen} fill="var(--dot-median)" />
                <path d={vif} fill="var(--dot-allume)" />
              </svg>
              <span
                className={aPrecip ? "meteo-precip meteo-precip-oui" : "meteo-precip"}
                aria-label={
                  pr == null
                    ? "Précipitations inconnues"
                    : aPrecip
                      ? `${j.neige ? "Neige" : "Pluie"} ${fmtNombre(pr)} mm`
                      : "Pas de précipitations"
                }
              >
                {j.neige ? (
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                    <path d="M12 3v18M4.2 7.5l15.6 9M4.2 16.5l15.6-9M9.5 4.5 12 7l2.5-2.5M9.5 19.5 12 17l2.5 2.5" />
                  </svg>
                ) : (
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                    <path d="M12 3c4 5 6 8 6 11a6 6 0 0 1-12 0c0-3 2-6 6-11z" />
                  </svg>
                )}
                {aPrecip ? `${fmtNombre(pr)} mm` : TIRET}
              </span>
              <span className="meteo-minmax">
                <span>{degres(j.min)}</span> <strong>{degres(j.max)}</strong>
              </span>
            </div>
          );
        })}
        <div className="meteo-reperes" aria-hidden="true">
          {reperes.map((v) => (
            <span key={v} style={{ left: `${(X(v) / 200) * 100}%` }}>
              {v}°
            </span>
          ))}
        </div>
      </div>
    </section>
  );
}

/* ---------- Qui croire ? ---------- */

const COULEURS_MATRICE = [
  "var(--dot-eteint)",
  "var(--dot-colonne)",
  "var(--dot-median)",
  "var(--dot-allume)",
];

function Matrice({ l }: { l: LigneSource }) {
  const d = ["", "", "", ""];
  matrice(l).forEach((n, i) => {
    d[n] += dot(4 + (i % 10) * 6, 4 + Math.floor(i / 10) * 6, n === 0 ? 1.4 : 2.2);
  });
  const aria =
    l.statut === "selected" && l.p != null
      ? `${fmtPourcent(l.p)} % de chances d'être la meilleure`
      : l.statut === "tied" && l.tete
        ? `Égalité ; ${nomLisible(l.tete.source)} en tête, ${fmtPourcent(l.tete.p)} % de chances d'être la meilleure`
        : l.statut === "tied"
        ? "Sources à égalité"
        : "Pas encore évaluée";
  return (
    <svg viewBox="0 0 62 62" className="meteo-matrice" role="img" aria-label={aria}>
      {d.map((p, k) => (
        <path key={k} d={p} fill={COULEURS_MATRICE[k]} />
      ))}
    </svg>
  );
}

function detailLigne(l: LigneSource): string | null {
  if (l.statut === "selected" && l.p != null && l.retenu) {
    const r = l.retenu;
    if (l.score === "ets")
      return `${fmtPourcent(l.p)} % · ETS ${fmtNombre(r.ets!, 2)}${l.seuil != null ? ` (seuil ${fmtNombre(l.seuil, 2)} mm)` : ""}`;
    return `${fmtPourcent(l.p)} % · erreur ${fmtNombre(r.mae!)} ${formatUnit(l.unite)} (IC 95 % ${fmtNombre(r.mae_ic_bas!)} à ${fmtNombre(r.mae_ic_haut!)})`;
  }
  if (l.statut === "tied" && l.tete) {
    // Le plancher est un fait, pas la cause : l'égalité peut aussi venir des IC ou du test DM.
    const plancher =
      l.plancher != null
        ? ` · précision de la station ${fmtNombre(l.plancher)} ${formatUnit(l.unite)}`
        : "";
    return `${fmtPourcent(l.tete.p)} % de chances d'être la meilleure · écart non concluant${plancher}`;
  }
  if (l.statut === "tied" && l.egalite.length) return l.egalite.map(nomLisible).join(", ");
  return null;
}

export function VueQuiCroire({
  meteo,
  selections,
}: {
  meteo: Meteo;
  selections?: Selections;
}) {
  const lignes = VARIABLES_SOURCES.map((v) =>
    ligneSource(v.variable, v.libelle, meteo, selections),
  );
  return (
    <section className="meteo-vue" aria-label="Qui croire ?">
      <div className="meteo-vue-tete">
        <span>Sorel-Tracy</span>
        <span>{fenetreJours(meteo.fenetre)} derniers jours · échéance 0-6 h</span>
      </div>
      <h2 className="meteo-vue-titre">Qui croire ?</h2>
      <p className="meteo-vue-sous">
        1 point = 1 % de chance d'être la meilleure source face à la station.
      </p>
      <div className="meteo-lignes">
        {lignes.map((l) => {
          const titre =
            l.statut === "selected"
              ? nomLisible(l.source!)
              : l.statut === "tied" && l.tete
                ? `Égalité · ${nomLisible(l.tete.source)} en tête`
                : l.statut === "tied"
                ? l.egalite.length >= 2
                  ? `Égalité entre ${l.egalite.length} sources`
                  : "Égalité"
                : "Pas encore évaluée";
          const detail = detailLigne(l);
          return (
            <a key={l.variable} href={`#previsions:${l.variable}`} className="meteo-ligne">
              <Matrice l={l} />
              <span className="meteo-ligne-texte">
                <span className="meteo-ligne-var">{l.libelle}</span>
                <span
                  className={
                    l.statut === "insufficient_data"
                      ? "meteo-ligne-titre meteo-ligne-attente"
                      : "meteo-ligne-titre"
                  }
                >
                  {titre}
                </span>
                {detail && <span className="meteo-ligne-detail">{detail}</span>}
              </span>
              {l.statut === "selected" && l.p != null && (
                <span className="meteo-ligne-pct">{fmtPourcent(l.p)}%</span>
              )}
              {l.statut === "tied" && l.tete && (
                <span className="meteo-ligne-pct meteo-ligne-pct-tete">
                  {fmtPourcent(l.tete.p)}%
                </span>
              )}
            </a>
          );
        })}
      </div>
    </section>
  );
}
