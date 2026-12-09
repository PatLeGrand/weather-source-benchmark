import type { Resource } from "../hooks/useResource";

interface PipelineSectionProps {
  sources: Resource<"sources">;
}

export function PipelineSection({ sources }: PipelineSectionProps) {
  return (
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
  );
}
