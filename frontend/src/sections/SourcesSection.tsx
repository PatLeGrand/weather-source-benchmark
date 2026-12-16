import { SourceCard } from "../components/SourceCard";
import { State } from "../components/State";
import { StationCard } from "../components/StationCard";
import type { Resource } from "../hooks/useResource";

interface SourcesSectionProps {
  sources: Resource<"sources">;
  stations: Resource<"stations">;
  now: number;
}

export function SourcesSection({ sources, stations, now }: SourcesSectionProps) {
  // La station (référence) d'abord ; son absence ne masque pas les fournisseurs.
  const locales = stations.data ?? [];
  return (
    <section aria-labelledby="sources-title">
      <div className="section-heading">
        <h2 id="sources-title">Les sources en direct</h2>
        <span className="section-meta">Collecte horaire · dernières 24 h</span>
      </div>
      {sources.data?.length || locales.length ? (
        <div className="sources-grid">
          {locales.map((station) => (
            <StationCard key={station.code} station={station} now={now} />
          ))}
          {sources.data?.map((source) => (
            <SourceCard key={source.id} source={source} now={now} />
          ))}
        </div>
      ) : null}
      {sources.data?.length ? null : (
        <State
          error={sources.error}
          retry={sources.retry}
          empty={sources.data ? "Aucune source disponible." : undefined}
        />
      )}
    </section>
  );
}
