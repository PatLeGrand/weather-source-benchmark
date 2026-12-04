import { SourceCard } from "../components/SourceCard";
import { State } from "../components/State";
import type { Resource } from "../hooks/useResource";

interface SourcesSectionProps {
  sources: Resource<"sources">;
  now: number;
}

export function SourcesSection({ sources, now }: SourcesSectionProps) {
  return (
    <section aria-labelledby="sources-title">
      <div className="section-heading">
        <h2 id="sources-title">Les sources en direct</h2>
        <span className="section-meta">Collecte horaire · dernières 24 h</span>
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
  );
}
