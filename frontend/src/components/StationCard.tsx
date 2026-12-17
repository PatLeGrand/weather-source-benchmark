import { completeness, local, number, relative, utc } from "../data";
import type { Station } from "../types";
import { Status } from "../ui/Status";

interface StationCardProps {
  station: Station;
  now: number;
}

/** Date UTC `AAAA-MM-JJ` affichée telle quelle, sans décalage de fuseau. */
function jour(date: string): string {
  return new Intl.DateTimeFormat("fr-CA", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(`${date}T00:00:00Z`));
}

/** En service dès 00:00 UTC le jour de la mise en service (même règle que l'API). */
function miseEnService(date: string | null, now: number): string {
  if (!date) return "Date de mise en service inconnue";
  return Date.parse(`${date}T00:00:00Z`) <= now
    ? `En service depuis le ${jour(date)}`
    : `Mise en service prévue le ${jour(date)}`;
}

/** Carte de la station locale : la référence des scores, pas une source de prévision. */
export function StationCard({ station, now }: StationCardProps) {
  const complete = completeness(station.completude_24h);
  const label = complete === null ? "Non disponible" : `${number(complete)} %`;
  return (
    <article className="source-card station-card">
      <div className="source-top">
        <h3>
          <span className="source-mark" />
          {station.nom}
        </h3>
        <Status status={station.statut} />
      </div>
      <p className="collection">
        Dernière collecte{" "}
        <strong>{relative(station.derniere_collecte, now)}</strong>
      </p>
      {station.derniere_observation ? (
        <time
          className="collection-time"
          dateTime={station.derniere_observation}
          title={utc(station.derniere_observation)}
        >
          Dernière heure observée : {local(station.derniere_observation, true)}
        </time>
      ) : (
        <span className="collection-time">Aucune heure observée</span>
      )}
      <div className="completeness">
        <span>Heures observées · 24 h</span>
        <strong>{label}</strong>
      </div>
      <div
        className="progress"
        role="meter"
        aria-label={`Heures observées par ${station.nom} sur 24 heures`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={complete ?? undefined}
        aria-valuetext={label}
      >
        <span style={{ width: `${complete ?? 0}%` }} />
      </div>
      <div className="source-bottom">
        <span>
          Station <strong>{station.source}</strong>
        </span>
        <span>
          {miseEnService(station.mise_en_service, now)}
        </span>
      </div>
    </article>
  );
}
