import { State } from "../ui/State";
import { Status } from "../ui/Status";
import { relative, utc } from "../data";
import type { Resource } from "../hooks/useResource";
import type { StatutSource } from "../types";
import { etatsPipeline, libelleEtat } from "./PipelineSection";

/** État du service (API et base) et fraîcheur de la dernière collecte. */
export function ServiceLine({
  health,
  now,
}: {
  health: Resource<"sante">;
  now: number;
}) {
  const healthStatus: StatutSource =
    health.data?.statut === "ok"
      ? "ok"
      : health.data?.statut === "retard"
        ? "retard"
        : ["erreur", "error", "ko"].includes(health.data?.statut ?? "")
          ? "erreur"
          : "inconnu";
  return (
    <>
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
    </>
  );
}

/** État de la station locale, déduit des scores (des paires existent ou non). */
export function StationNote({ scores }: { scores: Resource<"scores"> }) {
  const { station } = etatsPipeline(scores.data);
  return (
    <aside className="station-note">
      <span className="station-icon" aria-hidden="true">
        ◉
      </span>
      <div>
        <span className="eyebrow">DU CÔTÉ DU TERRAIN</span>
        {station ? (
          <>
            <h3>La station est en service.</h3>
            <p>
              Les prévisions arrivent chaque heure. <br />
              Les observations locales servent de référence.
            </p>
            <span className="pending-label live">En service</span>
          </>
        ) : station === false ? (
          <>
            <h3>La station se prépare.</h3>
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
            <h3>La station locale.</h3>
            <p>Les prévisions arrivent chaque heure.</p>
            <span className="pending-label">
              {libelleEtat(null, scores.error)}
            </span>
          </>
        )}
      </div>
    </aside>
  );
}
