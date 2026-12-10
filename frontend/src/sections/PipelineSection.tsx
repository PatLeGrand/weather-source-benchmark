import type { Resource } from "../hooks/useResource";
import type { Scores } from "../types";

interface PipelineSectionProps {
  sources: Resource<"sources">;
  scores: Resource<"scores">;
}

/** `null` : état inconnu (chargement ou erreur de l'API). */
type Etat = boolean | null;

const SANS_OBSERVATIONS = "observations station non disponibles";
const SANS_FILTRE = "aucun score pour ces filtres";

/**
 * État de la station et des scores, déduit de `/api/scores` (#203) appelé sans filtre
 * de variable ni d'échéance : des paires exploitables prouvent que la station livre des
 * observations ; une cellule, ou des agrégats hors des filtres, prouvent que les scores
 * tournent.
 */
export function etatsPipeline(scores: Scores | undefined): {
  station: Etat;
  scores: Etat;
} {
  if (!scores) return { station: null, scores: null };
  const calcules = scores.disponible || scores.raison === SANS_FILTRE;
  return {
    // L'API ne renvoie cette raison que sans paire pour les filtres donnés et sans
    // aucun agrégat : sans filtre, cela veut dire aucune observation exploitable.
    station: scores.raison !== SANS_OBSERVATIONS,
    scores: calcules,
  };
}

/** Libellé d'une étape ; `erreur` : l'API n'a pas pu être lue. */
export function libelleEtat(etat: Etat, erreur?: string): string {
  if (etat === null) return erreur ? "Indisponible" : "Vérification…";
  return etat ? "En place" : "À venir";
}

export function PipelineSection({ sources, scores }: PipelineSectionProps) {
  const etats = etatsPipeline(scores.data);
  const libelle = (etat: Etat) => libelleEtat(etat, scores.error);
  const etapes: {
    label: string;
    detail: string;
    etat: Etat;
    icon: string;
  }[] = [
    {
      label: "Station",
      detail: "Observations locales",
      etat: etats.station,
      icon: "◉",
    },
    {
      label: "Sources de prévision",
      detail: sources.data?.length
        ? `${sources.data.length} sources · collecte horaire`
        : "Collecte horaire",
      etat: true,
      icon: "≋",
    },
    {
      label: "Archive brute",
      detail: "Conservée, immuable",
      etat: true,
      icon: "▤",
    },
    {
      label: "Contrôle qualité",
      detail: "Validation des données",
      etat: true,
      icon: "✓",
    },
    {
      label: "Appariement",
      detail: "Alignement en UTC",
      etat: true,
      icon: "⇄",
    },
    {
      label: "Scores",
      detail: "Fiabilité et incertitude",
      etat: etats.scores,
      icon: "▥",
    },
  ];
  let note: string;
  if (etats.scores) {
    note =
      "La station et les sources de prévision alimentent l’archive ; chaque source est comparée aux observations locales, avec un intervalle de confiance.";
  } else if (etats.station) {
    note =
      "La station et les sources de prévision alimentent l’archive. Les scores attendent assez de paires pour être calculés.";
  } else if (etats.station === false) {
    note =
      "Les sources de prévision alimentent l’archive. La comparaison attend les premières observations locales.";
  } else {
    note = "Les sources de prévision alimentent l’archive.";
  }
  return (
    <section className="pipeline-section" aria-labelledby="pipeline-title">
      <div className="section-heading">
        <h2 id="pipeline-title">De la donnée à la confiance</h2>
        <span className="section-meta">
          Un parcours traçable, étape par étape
        </span>
      </div>
      <ol className="pipeline">
        {etapes.map((step) => (
          <li key={step.label} className={step.etat ? "done" : "pending"}>
            <span className="pipeline-icon" aria-hidden="true">
              {step.icon}
            </span>
            <strong>{step.label}</strong>
            <span>{step.detail}</span>
            <small>{libelle(step.etat)}</small>
          </li>
        ))}
      </ol>
      <p className="pipeline-note">{note}</p>
    </section>
  );
}
