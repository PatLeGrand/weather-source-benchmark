import { useState } from "react";
import { probabilite, unitLabel } from "../data";
import type { Resource } from "../hooks/useResource";
import { nomLisible } from "../selection";
import { State } from "../ui/State";
import {
  position,
  tranchesDisponibles,
  verdictTranche,
  type Barre,
  type Echelle,
  type Verdict,
} from "../verdict";
import { ServiceLine } from "./HealthSection";

interface VerdictSectionProps {
  selections: Resource<"selections">;
  variables: Resource<"variables">;
  health: Resource<"sante">;
  now: number;
  /** Nom lisible par code de source (/api/sources). */
  names: Record<string, string>;
}

const nombre = (v: number) =>
  new Intl.NumberFormat("fr-CA", { maximumFractionDigits: 2 }).format(v);
const signe = (v: number) =>
  new Intl.NumberFormat("fr-CA", {
    maximumFractionDigits: 2,
    signDisplay: "exceptZero",
  }).format(v);
const date = (iso: string) =>
  new Intl.DateTimeFormat("fr-CA", { day: "numeric", month: "short" }).format(new Date(iso));

/** Libellé accessible d'une barre, avec son IC ou son absence. */
function decrire(b: Barre, v: Verdict): string {
  if (v.score === "ets") {
    const ets = b.ets != null ? `ETS ${nombre(b.ets)}` : "ETS non disponible";
    if (b.reference) return `${b.nom} : ${ets}, référence des écarts`;
    return b.bas != null && b.haut != null
      ? `${b.nom} : ${ets}, écart au premier ${signe(b.centre)} (IC 95 % ${signe(b.bas)} à ${signe(b.haut)})`
      : `${b.nom} : ${ets}, écart au premier ${signe(b.centre)}, sans IC`;
  }
  const u = unitLabel(v.unite);
  return b.bas != null && b.haut != null
    ? `${b.nom} : erreur moyenne ${nombre(b.centre)} ${u} (IC 95 % ${nombre(b.bas)} à ${nombre(b.haut)})`
    : `${b.nom} : erreur moyenne ${nombre(b.centre)} ${u}, sans IC`;
}

/** Intervalles de confiance dessinés sur une échelle commune (« forest plot »). */
function IcBarres({ verdict }: { verdict: Verdict }) {
  const e: Echelle = verdict.echelle;
  const zero = verdict.score === "ets" ? position(0, e) : null;
  const borne = verdict.score === "ets" ? signe : nombre;
  return (
    <div className="ic-graphique">
    <ul className="ic-barres">
      {verdict.barres.map((b) => {
        const ic = b.bas != null && b.haut != null;
        const gauche = ic ? position(b.bas as number, e) : 0;
        const largeur = ic ? position(b.haut as number, e) - gauche : 0;
        return (
          <li
            key={b.source}
            className={`ic-ligne${b.enAvant ? " en-avant" : ""}${ic || b.reference ? "" : " sans-ic"}`}
            aria-label={decrire(b, verdict)}
          >
            <span className="ic-nom" aria-hidden="true">
              {b.nom}
            </span>
            <span className="ic-piste" aria-hidden="true">
              {zero !== null && <span className="ic-zero" style={{ left: `${zero}%` }} />}
              {ic && (
                <span
                  className="ic-intervalle"
                  style={{ left: `${gauche}%`, width: `${Math.max(largeur, 0.5)}%` }}
                />
              )}
              <span className="ic-point" style={{ left: `${position(b.centre, e)}%` }} />
            </span>
            <span className="ic-valeur" aria-hidden="true">
              {verdict.score === "ets"
                ? b.ets != null
                  ? nombre(b.ets)
                  : "–"
                : nombre(b.centre)}
              {!ic && !b.reference && <small> sans IC</small>}
            </span>
          </li>
        );
      })}
    </ul>
      <p className="ic-axe" aria-hidden="true">
        <span />
        <span className="ic-axe-bornes">
          <span>{borne(Number(e.min.toFixed(2)))}</span>
          <span>{borne(Number(e.max.toFixed(2)))}</span>
        </span>
      </p>
    </div>
  );
}

function VerdictCarte({ verdict: v }: { verdict: Verdict }) {
  const u = unitLabel(v.unite);
  const nomEnAvant = v.barres.find((b) => b.enAvant)?.nom;
  return (
    <article
      className={`verdict-carte statut-${v.statut}${v.expiree ? " expiree" : ""}`}
      aria-labelledby={`verdict-${v.variable}`}
    >
      <header className="verdict-tete">
        <h2 id={`verdict-${v.variable}`}>{v.libelle}</h2>
        {v.expiree && (
          <span className="badge-expiree" title={`Valide jusqu’au ${date(v.valideJusquAu)}`}>
            expirée
          </span>
        )}
      </header>
      {v.statut === "selected" ? (
        <div className="verdict-resultat">
          <div>
            <p className="verdict-source">{nomEnAvant ?? nomLisible(v.source)}</p>
            <p className="verdict-sous">chance d’être la meilleure source</p>
          </div>
          <p className="verdict-p">{probabilite(v.p)}</p>
        </div>
      ) : (
        <div className="verdict-resultat">
          <div>
            <p className="verdict-source">
              Égalité{v.tete && nomEnAvant ? ` · ${nomEnAvant} en tête` : ""}
            </p>
            <p className="verdict-sous">
              {v.tete
                ? "en tête sans être retenue : écart non concluant"
                : "aucune source ne se distingue"}
            </p>
          </div>
          {v.tete && <p className="verdict-p attenue">{probabilite(v.tete.p)}</p>}
        </div>
      )}
      <IcBarres verdict={v} />
      <p className="verdict-legende">
        {v.score === "ets"
          ? `Pluie ≥ ${nombre(v.seuil ?? 0)} mm · ETS, plus grand = meilleur. Barres : écart au premier, IC 95 % ; une barre qui touche 0 ne démontre aucun écart.`
          : `Erreur absolue moyenne en ${u}, plus petite = meilleure · IC 95 %.`}
        {v.statut === "tied" && v.plancher != null
          ? ` Plancher de la station : ${nombre(v.plancher)} ${u}.`
          : ""}
      </p>
    </article>
  );
}

/** En tête du tableau de bord : qui croire, par variable, pour une tranche d'échéance. */
export function VerdictSection({ selections, variables, health, now, names }: VerdictSectionProps) {
  const tranches = tranchesDisponibles(selections.data);
  const [choisie, setChoisie] = useState<string | null>(null);
  const tranche = choisie && tranches.includes(choisie) ? choisie : tranches[0];
  const nom = (s: string) => {
    const court = nomLisible(s);
    return court !== s ? court : (names[s] ?? s);
  };
  const resultat = tranche ? verdictTranche(selections.data, variables.data, tranche, nom) : null;

  let contenu;
  if (selections.error) contenu = <State error={selections.error} retry={selections.retry} />;
  else if (!selections.data) contenu = <State loading="Chargement des décisions…" />;
  else if (!resultat)
    contenu = (
      <State
        empty={`Aucune décision sur 90 jours pour l’instant${
          selections.data.raison ? ` : ${selections.data.raison}` : ""
        }.`}
      />
    );
  else
    contenu = (
      <>
        <div className="verdict-tranches" role="group" aria-label="Échéance de la prévision">
          {tranches.map((t) => (
            <button
              key={t}
              type="button"
              aria-pressed={t === tranche}
              onClick={() => setChoisie(t)}
            >
              {t} h
            </button>
          ))}
        </div>
        {resultat.verdicts.length > 0 ? (
          <div className="verdict-grille">
            {resultat.verdicts.map((v) => (
              <VerdictCarte key={v.variable} verdict={v} />
            ))}
          </div>
        ) : (
          <State empty={`Aucune variable évaluée pour l’échéance ${tranche} h.`} />
        )}
        {resultat.nonEvalues.length > 0 && (
          <div className="verdict-attente">
            <p>Pas encore évaluées :</p>
            <ul>
              {resultat.nonEvalues.map((n) => (
                <li key={n.variable}>
                  {n.libelle} <small>· {n.motif}</small>
                </li>
              ))}
            </ul>
          </div>
        )}
      </>
    );

  return (
    <section className="verdict" aria-labelledby="verdict-title">
      <p className="eyebrow">
        <span /> PLUSIEURS SOURCES. UN MÊME CIEL.
      </p>
      <h1 id="verdict-title" className="verdict-titre">
        Qui croire, ici&nbsp;?
      </h1>
      <p className="hero-description">
        Pour chaque variable, la source la plus fiable face à notre station sur les 90 derniers
        jours. Aucune source n’est désignée sans son intervalle de confiance à 95 %.
      </p>
      <ServiceLine health={health} now={now} />
      {contenu}
    </section>
  );
}
