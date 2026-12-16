import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { mockStore } from "../api";
import { useResource } from "../hooks/useResource";
import type { Meteo, Selections } from "../types";
import { BANDEAU_VENT, formatUnit } from "./labels";
import {
  HALO,
  LIBELLE_CONDITION,
  MOTS_FIABILITE,
  TIRET,
  VARIABLES_SOURCES,
  creneaux,
  dateCourte,
  decisionTranche,
  dot,
  etatStation,
  fenetreJours,
  fiabilite,
  fmtEntier,
  fmtNombre,
  fmtPourcent,
  heureLocale,
  libelleHeure,
  ligneSource,
  matrice,
  nomLisible,
  plageDates,
  pointCourant,
  semaine,
  serie,
  texteFraicheur,
  type Condition,
  type Creneau,
  type EtatStation,
  type Fiabilite,
  type LigneSource,
} from "./points";

type Ecran = "ici" | "vent" | "semaine" | "sources";
const ECRANS: Ecran[] = ["ici", "vent", "semaine", "sources"];

function lireEcran(): Ecran {
  const h = window.location.hash.replace("#", "") as Ecran;
  return ECRANS.includes(h) ? h : "ici";
}

function useEcran(): Ecran {
  const [ecran, setEcran] = useState<Ecran>(lireEcran);
  useEffect(() => {
    const f = () => {
      setEcran(lireEcran());
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", f);
    return () => window.removeEventListener("hashchange", f);
  }, []);
  return ecran;
}

function useMaintenant(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const id = window.setInterval(() => setNow(new Date()), 60_000);
    return () => window.clearInterval(id);
  }, []);
  return now;
}

/* ---------- Carte en points de la confluence Richelieu / Saint-Laurent ---------- */

function distanceSegments(px: number, py: number, pts: number[][]): number {
  let best = 1e9;
  for (let i = 0; i < pts.length - 1; i++) {
    const [ax, ay] = pts[i];
    const [bx, by] = pts[i + 1];
    const dx = bx - ax;
    const dy = by - ay;
    const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)));
    best = Math.min(best, Math.hypot(px - ax - t * dx, py - ay - t * dy));
  }
  return best;
}

const FOND_CARTE = (() => {
  const stl = [[0, 170], [110, 150], [200, 124], [262, 100], [320, 66], [390, 52]];
  const ric = [[236, 300], [226, 230], [214, 170], [208, 126]];
  let terre = "";
  let eau = "";
  for (let y = 33; y < 280; y += 9) {
    for (let x = 4; x < 390; x += 9) {
      const demi = x < 200 ? 14 : x < 262 ? 14 + (x - 200) * 0.25 : 30 + (x - 262) * 0.35;
      if (distanceSegments(x, y, stl) < demi || distanceSegments(x, y, ric) < 7) eau += dot(x, y, 1.1);
      else terre += dot(x, y, 1.6);
    }
  }
  return { terre, eau };
})();

function effets(cond: Condition | null): { flocons: string; traits: string } {
  let seed = 7;
  const rnd = () => {
    seed = (seed * 16807) % 2147483647;
    return seed / 2147483647;
  };
  let flocons = "";
  let traits = "";
  if (cond === "neige")
    for (let i = 0; i < 40; i++) flocons += dot(rnd() * 390, 30 + rnd() * 230, 1 + rnd() * 1.6);
  if (cond === "pluie")
    for (let i = 0; i < 46; i++) traits += `M${(rnd() * 400).toFixed(0)} ${(30 + rnd() * 230).toFixed(0)}l-4 12`;
  return { flocons, traits };
}

function Carte({ cond, enLigne }: { cond: Condition | null; enLigne: boolean }) {
  const { flocons, traits } = useMemo(() => effets(cond), [cond]);
  return (
    <svg className="pt-carte" viewBox="0 30 390 250" aria-hidden="true">
      <defs>
        <linearGradient id="pt-fondu" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#0A0C0F" stopOpacity="0" />
          <stop offset="1" stopColor="#0A0C0F" />
        </linearGradient>
      </defs>
      <path d={FOND_CARTE.terre} fill="#38404A" />
      <path d={FOND_CARTE.eau} fill="#1E5C8C" />
      <path d={traits} fill="none" stroke="#EEF1F4" strokeWidth="1.6" strokeLinecap="round" opacity=".5" />
      <path d={flocons} fill="#EEF1F4" opacity=".7" />
      {enLigne && (
        <>
          <circle cx="226" cy="146" r="22" fill="#FF8A3D" opacity=".12" />
          <circle cx="226" cy="146" r="11" fill="none" stroke="#FF8A3D" strokeWidth="1" opacity=".6" />
        </>
      )}
      <circle cx="226" cy="146" r="4.5" fill="#FF8A3D" />
      <rect x="0" y="200" width="390" height="80" fill="url(#pt-fondu)" />
    </svg>
  );
}

/* ---------- Éléments communs ---------- */

function Nav({ actif }: { actif: Ecran }) {
  const liens: [Ecran, string][] = [
    ["ici", "Ici"],
    ["semaine", "Semaine"],
    ["sources", "Qui croire ?"],
  ];
  return (
    <nav className="pt-nav" aria-label="Navigation principale">
      {liens.map(([e, l]) => (
        <a
          key={e}
          href={`#${e}`}
          aria-current={actif === e || (actif === "vent" && e === "ici") ? "page" : undefined}
        >
          {l}
        </a>
      ))}
    </nav>
  );
}

function Pastille({ f }: { f: Fiabilite }) {
  return <span className={`pt-pastille pt-pastille-${f}`} aria-hidden="true" />;
}

function signe(v: number | null | undefined): string {
  return v == null || !Number.isFinite(v) ? TIRET : `${fmtEntier(v)}°`;
}

/* ---------- Écran Ici ---------- */

const RAYON = 260;
const CY = 290;
function graduation(deg: number, r1: number, r2: number): string {
  const a = (deg * Math.PI) / 180;
  return `M${(171 + r1 * Math.sin(a)).toFixed(1)} ${(CY - r1 * Math.cos(a)).toFixed(1)}L${(171 + r2 * Math.sin(a)).toFixed(1)} ${(CY - r2 * Math.cos(a)).toFixed(1)}`;
}
const GRADUATIONS = Array.from({ length: 25 }, (_, k) => k - 12)
  .map((i) => graduation(i * 3, RAYON, RAYON + (i % 3 === 0 ? 12 : 6)))
  .join("");

function ArcHeures({
  liste,
  index,
  choisir,
}: {
  liste: Creneau[];
  index: number;
  choisir: (i: number) => void;
}) {
  return (
    <div className="pt-arc" role="group" aria-label="Choisir une heure">
      <svg viewBox="0 0 342 96" aria-hidden="true">
        <path d={GRADUATIONS} stroke="#4A525C" strokeWidth="1.5" strokeLinecap="round" />
        <path
          d={graduation(-36 + index * 18, RAYON - 4, RAYON + 16)}
          stroke="#EEF1F4"
          strokeWidth="3"
          strokeLinecap="round"
        />
      </svg>
      {liste.map((c, i) => {
        const a = ((-36 + i * 18) * Math.PI) / 180;
        const x = Math.max(30, Math.min(312, 171 + (RAYON + 20) * Math.sin(a)));
        const y = 50 + CY - (RAYON + 20) * Math.cos(a) - 26;
        const sel = i === index;
        return (
          <button
            key={c.t}
            type="button"
            className={sel ? "pt-heure pt-heure-sel" : "pt-heure"}
            aria-pressed={sel}
            style={{ left: `${(x / 342) * 100}%`, top: `${(y / 150) * 100}%` }}
            onClick={() => choisir(i)}
          >
            <span className="pt-heure-t">{signe(c.temp?.v)}</span>
            <span className="pt-heure-h">{c.estMaintenant ? "Maint." : libelleHeure(c.t)}</span>
          </button>
        );
      })}
    </div>
  );
}

function RangeeSources({ c, station, enLigne }: { c: Creneau; station: number | null; enLigne: boolean }) {
  const centre = c.temp?.v;
  const pos = (v: number) =>
    centre == null ? 171 : Math.max(5, Math.min(337, 171 + ((v - centre) / 10.6) * 342));
  let rail = "";
  for (let k = 0; k <= 37; k++) rail += dot(4 + k * 9.13, 15, 1.2);
  const srcs = c.valeurs.map((v) => dot(pos(v), 15, 4)).join("");
  const montrerStation = c.estMaintenant && enLigne && station != null && centre != null;
  return (
    <svg viewBox="0 0 342 30" className="pt-rangee" aria-hidden="true">
      <path d={rail} fill="#2A3038" />
      <path d={srcs} fill="#C9D0D7" />
      {montrerStation && (
        <circle cx={pos(station)} cy="15" r="7" fill="none" stroke="#FF8A3D" strokeWidth="2" />
      )}
    </svg>
  );
}

function FichePourquoi({ c, fermer }: { c: Creneau; fermer: () => void }) {
  const e = c.explication;
  const lo = c.valeurs.length ? Math.min(...c.valeurs) : null;
  const hi = c.valeurs.length ? Math.max(...c.valeurs) : null;
  useEffect(() => {
    const f = (ev: KeyboardEvent) => ev.key === "Escape" && fermer();
    window.addEventListener("keydown", f);
    return () => window.removeEventListener("keydown", f);
  }, [fermer]);
  return (
    <div className="pt-voile">
      <button type="button" className="pt-voile-fond" aria-label="Fermer" onClick={fermer} />
      <section className="pt-fiche" role="dialog" aria-modal="true" aria-label="Pourquoi cette valeur">
        <span className="pt-poignee" />
        <div className="pt-fiche-tete">
          <h2>Pourquoi {signe(c.temp?.v)} ?</h2>
          <button type="button" className="pt-fermer" aria-label="Fermer" onClick={fermer}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#EEF1F4" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6L6 18" />
            </svg>
          </button>
        </div>
        <div className="pt-fiche-grille">
          {e.statut === "selected" && e.p != null && e.source && (
            <>
              <span className="pt-doto pt-28">{fmtPourcent(e.p)}%</span>
              <span>
                <strong>{nomLisible(e.source)}</strong> est retenue : {fmtPourcent(e.p)} % de chances d'être la
                meilleure ici.
              </span>
              <span className="pt-doto pt-28">{fmtNombre(e.mae!)}°</span>
              <span>
                Erreur moyenne sur {e.jours} jours, entre {fmtNombre(e.icBas!)} et {fmtNombre(e.icHaut!)} (IC 95 %).
              </span>
            </>
          )}
          {e.statut === "tied" && (
            <>
              <span className="pt-doto pt-28">=</span>
              <span>
                Égalité{e.egalite.length >= 2 ? ` entre ${e.egalite.map(nomLisible).join(", ")}` : ""} : aucune
                source ne se détache sur {e.jours} jours, la valeur affichée est leur médiane.
              </span>
            </>
          )}
          {e.statut === "insufficient_data" && (
            <>
              <span className="pt-doto pt-28">{TIRET}</span>
              <span>Pas encore évaluée : la valeur affichée est la médiane des sources disponibles.</span>
            </>
          )}
          {lo != null && hi != null && (
            <>
              <span className="pt-doto pt-28">{c.valeurs.length}</span>
              <span>
                sources comparées. Elles diffèrent de {fmtNombre(hi - lo)}° à cette heure ; plus l'écart est faible,
                plus la prévision est sûre.
              </span>
            </>
          )}
        </div>
        <a className="pt-bouton" href="#sources" onClick={fermer}>
          Voir le classement complet
        </a>
      </section>
    </div>
  );
}

function EcranIci({ meteo, station, now }: { meteo: Meteo; station: EtatStation; now: Date }) {
  const liste = useMemo(() => creneaux(meteo, now), [meteo, now]);
  const [index, setIndex] = useState(0);
  const [fiche, setFiche] = useState(false);
  const i = Math.min(index, liste.length - 1);
  const c = liste[i];
  const halo = c.condition ? HALO[c.condition] : null;
  const lo = c.valeurs.length ? Math.min(...c.valeurs) : null;
  const hi = c.valeurs.length ? Math.max(...c.valeurs) : null;
  const quand =
    c.estMaintenant && station.enLigne && station.mesure != null
      ? `mesuré ${fmtNombre(station.mesure)}°`
      : c.estMaintenant
        ? "prévu"
        : `prévu pour ${libelleHeure(c.t)}`;
  const prec = c.condition === "neige" ? "Neige" : "Pluie";
  const tuiles: { label: string; v: string; unite: string; f: Fiabilite; href?: string }[] = [
    {
      label: "Vent",
      v: fmtEntier(c.vent?.v),
      unite: formatUnit(serie(meteo, "wind_speed_10m")?.unite ?? ""),
      f: fiabilite(c.vent),
      href: "#vent",
    },
    { label: prec, v: c.precip ? fmtNombre(c.precip.v) : TIRET, unite: "mm", f: fiabilite(c.precip) },
    { label: "Humidité", v: fmtEntier(c.humidite?.v), unite: "%", f: fiabilite(c.humidite) },
  ];
  return (
    <>
      <Carte cond={c.condition} enLigne={station.enLigne} />
      <header className="pt-tete-ici">
        <div>
          <h1>Sorel-Tracy</h1>
          <span className="pt-fraicheur">
            <span className={station.enLigne ? "pt-point-station" : "pt-point-station pt-hors"} />
            {texteFraicheur(station)}
          </span>
        </div>
        <span className="pt-date">{dateCourte(c.t)}</span>
      </header>
      <section className="pt-heros">
        {halo && <div className="pt-halo" style={{ background: `radial-gradient(closest-side, ${halo}, transparent)` }} />}
        <div className="pt-temp" aria-label={`Température ${signe(c.temp?.v)}`}>
          {signe(c.temp?.v)}
        </div>
        <div className="pt-ligne-mot">
          <span className="pt-mot">{c.condition ? LIBELLE_CONDITION[c.condition] : TIRET}</span>
          <span className="pt-quand">{quand}</span>
        </div>
        <button type="button" className="pt-accord" onClick={() => setFiche(true)} aria-label="Pourquoi cette valeur ? Voir les sources">
          <span className="pt-accord-tete">
            <span>
              {lo != null && hi != null
                ? `${c.valeurs.length} sources : ${fmtEntier(lo)}° à ${fmtEntier(hi)}°`
                : "Accord des sources indisponible"}
            </span>
            <span className="pt-pourquoi">
              Pourquoi ?
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#EEF1F4" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                <circle cx="12" cy="12" r="9" />
                <path d="M12 11v6M12 7.5v.5" />
              </svg>
            </span>
          </span>
          <RangeeSources c={c} station={station.mesure} enLigne={station.enLigne} />
        </button>
      </section>
      <ArcHeures liste={liste} index={i} choisir={setIndex} />
      <section className="pt-tuiles">
        {tuiles.map((t) => {
          const contenu = (
            <>
              <span className="pt-tuile-tete">
                {t.label}
                <Pastille f={t.f} />
              </span>
              <span className="pt-tuile-v">
                <span className="pt-doto">{t.v}</span>
                <span className="pt-unite"> {t.unite}</span>
              </span>
            </>
          );
          const aria = `${t.label} ${t.v} ${t.unite}, ${MOTS_FIABILITE[t.f]}`;
          return t.href ? (
            <a key={t.label} className="pt-tuile" href={t.href} aria-label={aria}>
              {contenu}
            </a>
          ) : (
            <div key={t.label} className="pt-tuile" role="group" aria-label={aria}>
              {contenu}
            </div>
          );
        })}
      </section>
      {fiche && <FichePourquoi c={c} fermer={() => setFiche(false)} />}
    </>
  );
}

/* ---------- Écran Vent ---------- */

function EcranVent({ meteo, selections, now }: { meteo: Meteo; selections?: Selections; now: Date }) {
  const sVent = serie(meteo, "wind_speed_10m");
  const pv = pointCourant(sVent?.points ?? [], now);
  const pr = pv
    ? serie(meteo, "wind_gusts_10m")?.points.find((p) => p.t === pv.t)
    : pointCourant(serie(meteo, "wind_gusts_10m")?.points ?? [], now);
  const unite = formatUnit(sVent?.unite ?? "");
  const vitesse = pv ? Math.max(0, Math.round(pv.v)) : null;
  const rafales = pr ? Math.max(0, Math.round(pr.v)) : null;
  const ligne = ligneSource("wind_speed_10m", "Vent", meteo, selections);
  const d = decisionTranche(meteo, selections, "wind_speed_10m");
  const cands = (d?.candidats ?? [])
    .filter((c) => c.mae != null && c.mae_ic_bas != null && c.mae_ic_haut != null)
    .sort((a, b) => a.mae! - b.mae!);
  const borne = Math.max(1, Math.ceil(Math.max(0, ...cands.map((c) => c.mae_ic_haut!))));
  const X = (v: number) => 4 + (v / borne) * 188;
  const egalite = ligne.statut === "tied" ? (ligne.egalite.length ? ligne.egalite : cands.map((c) => c.source)) : [];

  let eteints = "";
  let allumes = "";
  const n = vitesse == null ? 0 : Math.round(Math.min(1, vitesse / 60) * 60);
  for (let k = 0; k < 60; k++) {
    const a = ((k * 6 - 90) * Math.PI) / 180;
    const x = 115 + 104 * Math.cos(a);
    const y = 115 + 104 * Math.sin(a);
    if (k < n) allumes += dot(x, y, 3.6);
    else eteints += dot(x, y, 2.2);
  }
  const retenu = ligne.statut === "selected" ? ligne.retenu : undefined;
  return (
    <div className="pt-page">
      <header className="pt-tete-vent">
        <a href="#ici" aria-label="Retour" className="pt-retour">
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#EEF1F4" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M15 5l-7 7 7 7" />
          </svg>
          Vent
        </a>
        <span>{pv ? `${dateCourte(pv.t)} · ${heureLocale(pv.t)}\u00a0h` : ""}</span>
      </header>
      <div className="pt-anneau" role="img" aria-label={`${vitesse ?? TIRET} ${unite}, rafales ${rafales ?? TIRET}`}>
        <svg viewBox="0 0 230 230" aria-hidden="true">
          <path d={eteints} fill="#2A3038" />
          <path d={allumes} fill="#EEF1F4" />
        </svg>
        <div className="pt-anneau-centre">
          <span className="pt-doto pt-92">{vitesse ?? TIRET}</span>
          <span className="pt-gris">{unite}</span>
          <span className="pt-gris">
            rafales <span className="pt-doto pt-24 pt-blanc">{rafales ?? TIRET}</span>
          </span>
        </div>
      </div>
      <div className="pt-legende">
        <span className="pt-titre-15">
          Erreur moyenne · {fenetreJours(d?.fenetre)} jours <span className="pt-gris pt-normal">({unite})</span>
        </span>
        <span className="pt-gris pt-12">
          Point = erreur moyenne, trait = intervalle de confiance à 95 %. Plus à gauche, plus fiable.
        </span>
      </div>
      {cands.length > 0 ? (
        <div className="pt-barres">
          {cands.map((c) => {
            const fort = retenu?.source === c.source;
            const couleur = fort ? "#EEF1F4" : "#8A929C";
            return (
              <div
                key={c.source}
                className={fort ? "pt-barre pt-barre-forte" : "pt-barre"}
                role="img"
                aria-label={`${nomLisible(c.source)} : erreur moyenne ${fmtNombre(c.mae!)} ${unite}, de ${fmtNombre(c.mae_ic_bas!)} à ${fmtNombre(c.mae_ic_haut!)}`}
              >
                <span className="pt-barre-nom">{nomLisible(c.source)}</span>
                <svg viewBox="0 0 196 14" preserveAspectRatio="none" aria-hidden="true">
                  <path
                    d={Array.from({ length: borne + 1 }, (_, k) => `M${X(k).toFixed(1)} 0V14`).join("")}
                    stroke="#1E242B"
                    strokeWidth="1"
                  />
                  <path d={`M${X(c.mae_ic_bas!)} 7H${X(c.mae_ic_haut!)}`} stroke={couleur} strokeWidth="2" strokeLinecap="round" />
                  <circle cx={X(c.mae!)} cy="7" r={fort ? 5 : 4} fill={couleur} />
                </svg>
                <span className="pt-barre-v">{fmtNombre(c.mae!)}</span>
              </div>
            );
          })}
          <div className="pt-barre pt-axe">
            <span />
            <span className="pt-axe-graduations">
              {Array.from({ length: borne + 1 }, (_, k) => (
                <span key={k} style={{ left: `${(X(k) / 196) * 100}%` }}>
                  {k}
                </span>
              ))}
            </span>
            <span />
          </div>
        </div>
      ) : (
        <p className="pt-gris pt-13">Aucune erreur mesurée avec intervalle de confiance pour l'instant.</p>
      )}
      {ligne.statut === "selected" && ligne.p != null && retenu && (
        <div className="pt-verdict">
          <span className="pt-doto pt-48">{fmtPourcent(ligne.p)}%</span>
          <span>
            <strong>
              {nomLisible(ligne.source!)} : {fmtPourcent(ligne.p)} % de chances d'être la meilleure
            </strong>
            <br />
            <span className="pt-gris">
              Erreur {fmtNombre(retenu.mae!)} {unite} ({fmtNombre(retenu.mae_ic_bas!)} à {fmtNombre(retenu.mae_ic_haut!)})
            </span>
          </span>
        </div>
      )}
      {ligne.statut === "tied" && (
        <p className="pt-gris pt-15">
          Égalité{egalite.length ? ` entre ${egalite.map(nomLisible).join(", ")}` : ""}
        </p>
      )}
      {ligne.statut === "insufficient_data" && <p className="pt-gris pt-15">Pas encore évaluée</p>}
      <p className="pt-note">{BANDEAU_VENT}</p>
    </div>
  );
}

/* ---------- Écran Semaine ---------- */

function EcranSemaine({ meteo, now }: { meteo: Meteo; now: Date }) {
  const jours = useMemo(() => semaine(meteo, now), [meteo, now]);
  if (!jours.length)
    return (
      <div className="pt-page pt-etat" role="status">
        Aucune prévision de température pour les prochains jours.
      </div>
    );
  const lo = Math.floor(Math.min(...jours.map((j) => j.minSources)));
  const hi = Math.ceil(Math.max(...jours.map((j) => j.maxSources)));
  const N = 23;
  const pas = Math.max(1, hi - lo) / (N - 1);
  const X = (t: number) => 4 + ((t - lo) / (pas * (N - 1))) * 192;
  const etapes = [10, 5, 2, 1].find((e) => Math.floor(hi / e) - Math.ceil(lo / e) >= 2) ?? 1;
  const reperes: number[] = [];
  for (let v = Math.ceil(lo / etapes) * etapes; v <= hi; v += etapes) reperes.push(v);
  return (
    <div className="pt-page">
      <header className="pt-tete">
        <span className="pt-lieu">Sorel-Tracy</span>
        <span>{plageDates(jours)}</span>
      </header>
      <h1 className="pt-grand-titre pt-60">{jours.length} jours</h1>
      <p className="pt-gris pt-13 pt-sous-titre">Points pâles : les sources hésitent.</p>
      <div className="pt-jours">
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
            <div key={j.cle} className="pt-jour">
              <span className="pt-jour-nom">
                <span className={j.estAujourdhui ? "pt-blanc pt-12" : "pt-gris pt-12"}>
                  {j.estAujourdhui ? "Auj." : j.jourSemaine}
                </span>
                <span className="pt-jour-num">{j.numero}</span>
              </span>
              <svg viewBox="0 0 200 16" role="img" aria-label={`De ${signe(j.min)} à ${signe(j.max)}, les sources disent ${signe(j.minSources)} à ${signe(j.maxSources)}`}>
                <path d={pale} fill="#1E242B" />
                <path d={moyen} fill="#5D6670" />
                <path d={vif} fill="#EEF1F4" />
              </svg>
              <span
                className={aPrecip ? "pt-precip pt-precip-oui" : "pt-precip"}
                aria-label={pr == null ? "Précipitations inconnues" : aPrecip ? `${j.neige ? "Neige" : "Pluie"} ${fmtNombre(pr)} mm` : "Pas de précipitations"}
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
              <span className="pt-minmax">
                <span className="pt-gris">{signe(j.min)}</span> <strong>{signe(j.max)}</strong>
              </span>
            </div>
          );
        })}
        <div className="pt-reperes">
          {reperes.map((v) => (
            <span key={v} style={{ left: `${(X(v) / 200) * 100}%` }}>
              {v}°
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}

/* ---------- Écran Qui croire ? ---------- */

const COULEURS_MATRICE = ["#1E242B", "#5D6670", "#A9B1BA", "#EEF1F4"];

function Matrice({ l }: { l: LigneSource }) {
  const niveaux = matrice(l);
  const d = ["", "", "", ""];
  niveaux.forEach((n, i) => {
    d[n] += dot(4 + (i % 10) * 6, 4 + Math.floor(i / 10) * 6, n === 0 ? 1.4 : 2.2);
  });
  const aria =
    l.statut === "selected" && l.p != null
      ? `${fmtPourcent(l.p)} % de chances d'être la meilleure`
      : l.statut === "tied"
        ? "Sources à égalité"
        : "Pas encore évaluée";
  return (
    <svg viewBox="0 0 62 62" className="pt-matrice" role="img" aria-label={aria}>
      {d.map((p, k) => (
        <path key={k} d={p} fill={COULEURS_MATRICE[k]} />
      ))}
    </svg>
  );
}

function detailLigne(l: LigneSource): string | null {
  const u = formatUnit(l.unite);
  if (l.statut === "selected" && l.p != null && l.retenu) {
    const r = l.retenu;
    if (l.score === "ets")
      return `${fmtPourcent(l.p)} % · ETS ${fmtNombre(r.ets!, 2)}${l.seuil != null ? ` (seuil ${fmtNombre(l.seuil, 2)} mm)` : ""}`;
    return `${fmtPourcent(l.p)} % · erreur ${fmtNombre(r.mae!)} ${u} (${fmtNombre(r.mae_ic_bas!)} à ${fmtNombre(r.mae_ic_haut!)})`;
  }
  if (l.statut === "tied" && l.egalite.length) return l.egalite.map(nomLisible).join(", ");
  return null;
}

function EcranSources({ meteo, selections }: { meteo: Meteo; selections?: Selections }) {
  const lignes = VARIABLES_SOURCES.map((v) => ligneSource(v.variable, v.libelle, meteo, selections));
  return (
    <div className="pt-page">
      <header className="pt-tete">
        <span className="pt-lieu">Sorel-Tracy</span>
        <span>{fenetreJours(meteo.fenetre)} derniers jours</span>
      </header>
      <h1 className="pt-grand-titre pt-44">Qui croire ?</h1>
      <p className="pt-gris pt-13 pt-sous-titre">1 point = 1 % de chance d'être la meilleure source.</p>
      <div className="pt-lignes">
        {lignes.map((l) => {
          const titre =
            l.statut === "selected"
              ? nomLisible(l.source!)
              : l.statut === "tied"
                ? l.egalite.length >= 2
                  ? `Égalité entre ${l.egalite.length} sources`
                  : "Égalité"
                : "Pas encore évaluée";
          const detail = detailLigne(l);
          const contenu = (
            <>
              <Matrice l={l} />
              <span className="pt-ligne-texte">
                <span className="pt-gris pt-12">{l.libelle}</span>
                <span className={l.statut === "insufficient_data" ? "pt-ligne-titre pt-gris" : "pt-ligne-titre"}>{titre}</span>
                {detail && <span className="pt-gris pt-12">{detail}</span>}
              </span>
              {l.statut === "selected" && l.p != null && (
                <span className="pt-doto pt-26">{fmtPourcent(l.p)}%</span>
              )}
            </>
          );
          return l.variable === "wind_speed_10m" ? (
            <a key={l.variable} href="#vent" className="pt-ligne">
              {contenu}
            </a>
          ) : (
            <div key={l.variable} className="pt-ligne">
              {contenu}
            </div>
          );
        })}
      </div>
    </div>
  );
}

/* ---------- Application ---------- */

export default function MeteoApp() {
  const ecran = useEcran();
  const now = useMaintenant();
  const enMock = useSyncExternalStore(mockStore.subscribe, mockStore.getSnapshot);
  const meteo = useResource("meteo", "lieu=sta-01&heures=168");
  const obs = useResource("observations", "lieu=sta-01&variable=temperature_2m&heures=6");
  const selections = useResource("selections", "fenetre=90j");
  const station = useMemo(() => etatStation(obs.data, now), [obs.data, now]);

  let contenu;
  if (meteo.error)
    contenu = (
      <div className="pt-page pt-etat">
        <p>{meteo.error}</p>
        <button type="button" className="pt-bouton" onClick={meteo.retry}>
          Réessayer
        </button>
      </div>
    );
  else if (!meteo.data)
    contenu = (
      <div className="pt-page pt-etat" role="status">
        Chargement…
      </div>
    );
  else if (ecran === "vent") contenu = <EcranVent meteo={meteo.data} selections={selections.data} now={now} />;
  else if (ecran === "semaine") contenu = <EcranSemaine meteo={meteo.data} now={now} />;
  else if (ecran === "sources") contenu = <EcranSources meteo={meteo.data} selections={selections.data} />;
  else contenu = <EcranIci meteo={meteo.data} station={station} now={now} />;

  return (
    <div className="pt-app">
      {enMock && (
        <div className="pt-mock" role="note">
          Données d'exemple : l'API est injoignable.
        </div>
      )}
      <main className="pt-main">{contenu}</main>
      <Nav actif={ecran} />
    </div>
  );
}
