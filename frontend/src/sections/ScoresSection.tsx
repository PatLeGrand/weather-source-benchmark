import { State } from "../components/State";
import {
  intervalle,
  leadBinForHorizon,
  number,
  probabilite,
  unitLabel,
  utc,
} from "../data";
import type { Resource } from "../hooks/useResource";
import type { CelluleScores, Decision, ScoreSource } from "../types";

interface ScoresSectionProps {
  scores: Resource<"scores">;
  selections: Resource<"selections">;
  /** Variable et horizon choisis dans la section Prévisions. */
  variable: string;
  heures: number;
  /** Nom lisible par code de source ; à défaut, le code est affiché. */
  names: Record<string, string>;
}

const FENETRES: Record<string, string> = {
  "30j": "30 jours glissants",
  "90j": "90 jours glissants",
  cumul: "Cumul depuis le début",
};
const ORDRE_FENETRES = ["90j", "cumul", "30j"];

/** Variables pour lesquelles MAE, RMSE et biais seuls ne suffisent pas à juger une source. */
const MISES_EN_GARDE: Record<string, string> = {
  precipitation_1h:
    "Pluie : MAE et RMSE récompensent une prévision constante de 0 mm, et la pluie est rare. " +
    "Ces scores ne disent pas si une source annonce bien la pluie (voir le score de Brier).",
  wind_direction_10m:
    "Direction du vent : l’écart est mesuré sur le cercle ; le biais indique une rotation " +
    "moyenne, pas une erreur qui se compense.",
};

const capitalize = (text: string) =>
  text.charAt(0).toUpperCase() + text.slice(1);
const plural = (n: number, mot: string) =>
  `${number(n)} ${mot}${n === 1 ? "" : "s"}`;

const ets = (value: number) =>
  new Intl.NumberFormat("fr-CA", { maximumFractionDigits: 2 }).format(value);

/**
 * Pluie (#257) : la retenue a le plus grand ETS ; l'écart au second n'est cité qu'avec son IC
 * (différence appariée, premier − source).
 */
function EtsBlock({ decision }: { decision: Decision }) {
  const retenu = decision.candidats.find((c) => c.source === decision.source);
  const ecarts = decision.candidats.filter(
    (c) => c.d_ets != null && c.d_ets_ic_bas != null && c.d_ets_ic_haut != null,
  );
  const plusProche = ecarts.reduce<(typeof ecarts)[number] | undefined>(
    (min, c) =>
      min === undefined || (c.d_ets ?? 0) < (min.d_ets ?? 0) ? c : min,
    undefined,
  );
  if (!retenu || retenu.ets == null) return null;
  return (
    <p className="muted">
      Score ETS (pluie ≥ {ets(decision.seuil ?? 0)} mm, plus grand = meilleur) :{" "}
      {ets(retenu.ets)}
      {plusProche &&
        ` ; écart au second : ${ets(plusProche.d_ets ?? 0)} (IC 95 % ${ets(
          plusProche.d_ets_ic_bas ?? 0,
        )} à ${ets(plusProche.d_ets_ic_haut ?? 0)})`}
    </p>
  );
}

function DecisionBlock({
  decision,
  name,
  unite,
}: {
  decision: Decision;
  name: (code: string) => string;
  unite: string;
}) {
  const retenu = decision.candidats.find((c) => c.source === decision.source);
  return (
    <div className={`decision decision-${decision.statut}`}>
      {decision.statut === "selected" && decision.source && (
        <>
          <p className="decision-title">
            <strong>Source retenue : {name(decision.source)}</strong>
            {decision.p_meilleur !== null && (
              <>
                {" "}
                — probabilité d’être la meilleure :{" "}
                {probabilite(decision.p_meilleur)}
              </>
            )}
          </p>
          {retenu && retenu.mae !== null && (
            <p className="muted">
              MAE de la source retenue :{" "}
              {intervalle(
                {
                  valeur: retenu.mae,
                  ic_bas: retenu.mae_ic_bas,
                  ic_haut: retenu.mae_ic_haut,
                },
                unite,
              )}
            </p>
          )}
          {decision.score === "ets" && retenu && (
            <EtsBlock decision={decision} />
          )}
        </>
      )}
      {decision.statut === "tied" && (
        <>
          <p className="decision-title">
            <strong>Ex æquo : aucune source ne se distingue</strong>
          </p>
          <p className="muted">Sources indiscernables :</p>
          <ul>
            {decision.candidats.map((candidat) => (
              <li key={candidat.source}>
                {name(candidat.source)}
                {candidat.p_meilleur !== null &&
                  ` — P(meilleur) ${probabilite(candidat.p_meilleur)}`}
              </li>
            ))}
          </ul>
        </>
      )}
      {decision.statut === "insufficient_data" && (
        <p className="decision-title">
          <strong>Données insuffisantes</strong>
        </p>
      )}
      {decision.statut !== "selected" && decision.motif && (
        <p className="muted">Motif : {decision.motif}</p>
      )}
      <p className="muted">
        Période du {utc(decision.periode_debut)} au {utc(decision.periode_fin)}.
        {decision.expiree && (
          <>
            {" "}
            <span className="badge-expiree">expirée</span> (valide jusqu’au{" "}
            {utc(decision.valide_jusqu_au)})
          </>
        )}
      </p>
    </div>
  );
}

function ScoresTable({
  cellule,
  name,
  titre,
  decision,
}: {
  cellule: CelluleScores;
  name: (code: string) => string;
  titre: string;
  decision: Decision | undefined;
}) {
  const unite = unitLabel(cellule.unite);
  const parMae = [...cellule.sources].sort(
    (a, b) => a.mae.valeur - b.mae.valeur,
  );
  // Rang seulement si la décision de la même fenêtre est « selected », encore valide, que toutes
  // les sources sont classées et que la source retenue est bien la première par MAE (avec
  // l'hystérésis, une source maintenue peut ne plus l'être : le rang contredirait la décision).
  const tousClasses =
    decision?.statut === "selected" &&
    !decision.expiree &&
    cellule.sources.length > 0 &&
    cellule.sources.every((s) => s.classee) &&
    parMae[0]?.source === decision.source;
  // Tri d'affichage seulement : par MAE si un classement existe, sinon par code (pas de classement).
  const sources: ScoreSource[] = tousClasses
    ? parMae
    : [...cellule.sources].sort((a, b) => a.source.localeCompare(b.source));
  const miseEnGarde = MISES_EN_GARDE[cellule.variable];
  return (
    <>
      {miseEnGarde && (
        <p className="muted" role="note">
          {miseEnGarde}
        </p>
      )}
      <div
        className="table-scroll scores-table"
        tabIndex={0}
        role="region"
        aria-label={`Tableau des scores, ${titre}`}
      >
        <table>
          <caption>
            Scores {titre.toLowerCase()} : erreur absolue moyenne (MAE), erreur
            quadratique (RMSE) et biais, avec intervalle de confiance à 95 % «
            valeur [bas ; haut] ».{" "}
            {tousClasses
              ? "Sources classées par MAE croissante."
              : "Aucun classement possible : sources en ordre alphabétique."}
          </caption>
          <thead>
            <tr>
              {tousClasses && <th scope="col">Rang</th>}
              <th scope="col">Source</th>
              <th scope="col">MAE</th>
              <th scope="col">RMSE</th>
              <th scope="col">Biais</th>
              <th scope="col">P(meilleur)</th>
              <th scope="col">N</th>
            </tr>
          </thead>
          <tbody>
            {sources.map((source, i) => (
              <tr key={source.source}>
                {tousClasses && <td>{i + 1}</td>}
                <th scope="row">{name(source.source)}</th>
                {source.statut === "insufficient_data" ? (
                  <td colSpan={3}>Données insuffisantes</td>
                ) : (
                  <>
                    <td>{intervalle(source.mae, unite)}</td>
                    <td>{intervalle(source.rmse, unite)}</td>
                    <td>{intervalle(source.biais, unite)}</td>
                  </>
                )}
                <td>
                  {source.classee && source.p_meilleur !== null
                    ? probabilite(source.p_meilleur)
                    : "—"}
                </td>
                <td>{number(source.n)} paires</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function ScoresSection({
  scores,
  selections,
  variable,
  heures,
  names,
}: ScoresSectionProps) {
  const leadBin = leadBinForHorizon(heures);
  const name = (code: string) => names[code] ?? code;
  const cellules = (scores.data?.cellules ?? []).filter(
    (c) => c.variable === variable && c.lead_bin === leadBin,
  );
  const decisions = (selections.data?.decisions ?? []).filter(
    (d) => d.variable === variable && d.lead_bin === leadBin,
  );
  const fenetres = ORDRE_FENETRES.filter(
    (f) =>
      cellules.some((c) => c.fenetre === f) ||
      decisions.some((d) => d.fenetre === f),
  );
  return (
    <section className="panel scores-panel" aria-labelledby="scores-title">
      <div className="section-heading">
        <h2 id="scores-title">Scores de fiabilité</h2>
        <span className="mini-label">IC 95 %</span>
      </div>
      <p className="muted">
        Erreurs mesurées face aux observations des stations, pour la tranche
        d’échéance {leadBin} h (horizon choisi : {heures} h). Les scores
        agrègent les stations ; les valeurs sont calculées côté serveur.
      </p>
      {scores.data ? (
        <>
          {!scores.data.disponible && (
            <div className="waiting-box" role="status">
              <h3>Scores non disponibles</h3>
              <p>{capitalize(scores.data.raison ?? "raison non précisée")}</p>
              <span className="pairs">
                {plural(scores.data.paires, "paire")} prévision / observation
              </span>
            </div>
          )}
          {scores.data.disponible && (
            <p className="pairs">
              {plural(scores.data.paires, "paire")} prévision / observation pour
              cette variable et la tranche {leadBin} h
            </p>
          )}
          {selections.error && (
            <State error={selections.error} retry={selections.retry} />
          )}
          {selections.data && !selections.data.disponible && (
            <p className="muted" role="status">
              Décision de sélection indisponible :{" "}
              {selections.data.raison ?? "raison non précisée"}.
            </p>
          )}
          {scores.data.disponible && fenetres.length === 0 && (
            <State
              empty={`Aucun score pour ${variable} sur la tranche ${leadBin} h.`}
            />
          )}
          {fenetres.map((fenetre) => {
            const cellule = cellules.find((c) => c.fenetre === fenetre);
            const decision = decisions.find((d) => d.fenetre === fenetre);
            const titre = FENETRES[fenetre] ?? fenetre;
            return (
              <section
                key={fenetre}
                className="scores-window"
                aria-labelledby={`scores-${fenetre}`}
              >
                <h3 id={`scores-${fenetre}`}>{titre}</h3>
                {decision && (
                  <DecisionBlock
                    decision={decision}
                    name={name}
                    unite={unitLabel(
                      cellule?.unite ?? cellules[0]?.unite ?? "",
                    )}
                  />
                )}
                {cellule ? (
                  <>
                    <p className="pairs">
                      {cellule.n_instants !== null
                        ? `${plural(cellule.n_instants, "instant")} apparié${cellule.n_instants === 1 ? "" : "s"}`
                        : "Nombre d’instants non disponible"}
                      {" · "}du {utc(cellule.periode_debut)} au{" "}
                      {utc(cellule.periode_fin)}
                    </p>
                    <ScoresTable
                      cellule={cellule}
                      name={name}
                      titre={titre}
                      decision={decision}
                    />
                  </>
                ) : (
                  <p className="muted">Aucun score pour cette fenêtre.</p>
                )}
              </section>
            );
          })}
        </>
      ) : (
        <State error={scores.error} retry={scores.retry} />
      )}
    </section>
  );
}
