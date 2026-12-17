import type { CSSProperties } from "react";
import {
  completeness,
  local,
  number,
  relative,
  sourceColor,
  utc,
} from "../data";
import type { Source } from "../types";
import { Status } from "../ui/Status";

interface SourceCardProps {
  source: Source;
  now: number;
}

export function SourceCard({ source, now }: SourceCardProps) {
  const complete = completeness(source.completude_24h);
  return (
    <article
      className="source-card"
      style={{ "--source-color": sourceColor(source.id) } as CSSProperties}
    >
      <div className="source-top">
        <h3>
          <span className="source-mark" />
          {source.nom}
        </h3>
        <Status status={source.statut} />
      </div>
      <p className="collection">
        Dernière collecte{" "}
        <strong>{relative(source.derniere_collecte, now)}</strong>
      </p>
      {source.derniere_collecte ? (
        <time
          className="collection-time"
          dateTime={source.derniere_collecte}
          title={utc(source.derniere_collecte)}
        >
          {local(source.derniere_collecte, true)}
        </time>
      ) : (
        <span className="collection-time">Heure non disponible</span>
      )}
      <div className="completeness">
        <span>Complétude · 24 h</span>
        <strong>
          {complete === null ? "Non disponible" : `${number(complete)} %`}
        </strong>
      </div>
      <div
        className="progress"
        role="meter"
        aria-label={`Complétude de ${source.nom} sur 24 heures`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={complete ?? undefined}
        aria-valuetext={
          complete === null ? "Non disponible" : `${number(complete)} %`
        }
      >
        <span style={{ width: `${complete ?? 0}%` }} />
      </div>
      <div className="source-bottom">
        <span>
          <strong>{number(source.appels_24h)}</strong> appels / 24 h
        </span>
        <span>
          <strong>{number(source.incidents_24h)}</strong> incident
          {source.incidents_24h === 1 ? "" : "s"} / 24 h
        </span>
      </div>
    </article>
  );
}
