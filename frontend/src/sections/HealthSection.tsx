import { State } from "../components/State";
import { Status } from "../components/Status";
import { relative, utc } from "../data";
import type { Resource } from "../hooks/useResource";
import type { StatutSource } from "../types";
import { etatsPipeline, libelleEtat } from "./PipelineSection";

interface HealthSectionProps {
  health: Resource<"sante">;
  scores: Resource<"scores">;
  now: number;
}

export function HealthSection({ health, scores, now }: HealthSectionProps) {
  const { station } = etatsPipeline(scores.data);
  const healthStatus: StatutSource =
    health.data?.statut === "ok"
      ? "ok"
      : health.data?.statut === "retard"
        ? "retard"
        : ["erreur", "error", "ko"].includes(health.data?.statut ?? "")
          ? "erreur"
          : "inconnu";
  return (
    <section className="hero">
      <div>
        <p className="eyebrow">
          <span /> PLUSIEURS SOURCES. UN MÊME CIEL.
        </p>
        <h1>
          Quelle source de prévision colle le mieux à la réalité, ici&nbsp;?
        </h1>
        <p className="hero-description">
          {station
            ? "Observons les prévisions côte à côte et mesurons leur fiabilité face aux observations de notre station locale."
            : "Observons les prévisions côte à côte. Les observations de notre station locale permettront de mesurer leur fiabilité."}
        </p>
        <div className="health-line">
          <Status
            status={healthStatus}
            label={
              health.data
                ? healthStatus === "ok" && health.data.base
                  ? "Service opérationnel"
                  : health.data.base
                    ? `Service : ${health.data.statut}`
                    : "Base de données indisponible"
                : "Santé en attente"
            }
          />
          {health.data && (
            <span
              title={
                health.data.derniere_collecte
                  ? utc(health.data.derniere_collecte)
                  : undefined
              }
            >
              Mis à jour {relative(health.data.derniere_collecte, now)}
            </span>
          )}
        </div>
        {health.error && <State error={health.error} retry={health.retry} />}
      </div>
      <aside className="station-note">
        <span className="station-icon" aria-hidden="true">
          ◉
        </span>
        <div>
          <span className="eyebrow">DU CÔTÉ DU TERRAIN</span>
          {station ? (
            <>
              <h2>La station est en service.</h2>
              <p>
                Les prévisions arrivent chaque heure. <br />
                Les observations locales servent de référence.
              </p>
              <span className="pending-label live">En service</span>
            </>
          ) : station === false ? (
            <>
              <h2>La station se prépare.</h2>
              <p>
                Les prévisions arrivent chaque heure. <br />
                Les observations locales sont à venir.
              </p>
              <span className="pending-label">
                En attente de mise en service
              </span>
            </>
          ) : (
            <>
              <h2>La station locale.</h2>
              <p>Les prévisions arrivent chaque heure.</p>
              <span className="pending-label">
                {libelleEtat(null, scores.error)}
              </span>
            </>
          )}
        </div>
      </aside>
    </section>
  );
}
