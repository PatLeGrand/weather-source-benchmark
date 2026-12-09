import { State } from "../components/State";
import { number } from "../data";
import type { Resource } from "../hooks/useResource";

interface ScoresSectionProps {
  scores: Resource<"scores">;
}

export function ScoresSection({ scores }: ScoresSectionProps) {
  return (
    <section className="panel scores-panel" aria-labelledby="scores-title">
      <div className="section-heading">
        <h2 id="scores-title">Scores de fiabilité</h2>
        <span className="lock-icon" aria-hidden="true">
          ◷
        </span>
      </div>
      <div className="waiting-box">
        <span className="pending-label">STATION À VENIR</span>
        <h3>En attente des observations de la station</h3>
        {scores.data ? (
          <>
            <p>
              {scores.data.disponible
                ? `${number(scores.data.cellules.length)} cellule${
                    scores.data.cellules.length === 1 ? "" : "s"
                  } de scores disponible${scores.data.cellules.length === 1 ? "" : "s"}`
                : (scores.data.raison ?? "").charAt(0).toUpperCase() +
                  (scores.data.raison ?? "").slice(1)}
            </p>
            <span className="pairs">
              {number(scores.data.paires)} paire
              {scores.data.paires === 1 ? "" : "s"} prévision / observation
              disponible{scores.data.paires === 1 ? "" : "s"}
            </span>
          </>
        ) : (
          <State error={scores.error} retry={scores.retry} />
        )}
      </div>
      <h4>Comment la fiabilité sera mesurée</h4>
      <ol className="method">
        <li>Apparier prévision et observation à la même heure UTC.</li>
        <li>Calculer MAE / RMSE par source, lieu, variable et échéance.</li>
        <li>
          Accompagner les résultats d’un intervalle de confiance par bootstrap.
        </li>
      </ol>
    </section>
  );
}
