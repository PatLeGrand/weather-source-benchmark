export type ISODate = string;
export interface Sante {
  statut: string;
  base: boolean;
  derniere_collecte: ISODate | null;
  derniere_normalisation: ISODate | null;
  genere_le: ISODate | null;
}
export type StatutSource = "ok" | "retard" | "erreur" | "inconnu";
export interface Source {
  id: string;
  nom: string;
  statut: StatutSource;
  derniere_collecte: ISODate | null;
  appels_24h: number;
  incidents_24h: number;
  /** Pourcentage 0–100. */
  completude_24h: number | null;
}
export interface Station {
  code: string;
  nom: string;
  /** Source normalisée : `wu-pws/<id>` ou `station:<code>`. */
  source: string;
  mise_en_service: string | null;
  statut: Exclude<StatutSource, "erreur">;
  derniere_collecte: ISODate | null;
  derniere_observation: ISODate | null;
  /** Heures observées valides sur les 24 dernières heures closes, 0–100. */
  completude_24h: number | null;
}
export interface Lieu {
  code: string;
  nom: string;
  lat: number;
  lon: number;
}
export interface Variable {
  code: string;
  nom: string;
  unite: string;
}
export interface Serie {
  source: string;
  modele: string;
  emis_le: ISODate;
  points: { t: ISODate; v: number | null }[];
}
export interface Previsions {
  lieu: string;
  variable: string;
  unite: string;
  series: Serie[];
  exclues?: { source: string; raison: string }[];
}
export interface PointObservation {
  t: ISODate;
  v: number;
  /** false : écartée par le contrôle qualité ou antérieure à la mise en service. */
  valide: boolean;
}
export type RaisonObservations =
  | "aucune station pour ce lieu"
  | "variable non mesurée par la station"
  | "station pas encore en service"
  | "aucune observation valide sur la période";
export interface Observations {
  lieu: string;
  variable: string;
  unite: string;
  station: string | null;
  /** Date UTC (AAAA-MM-JJ). */
  mise_en_service: string | null;
  debut: ISODate;
  fin: ISODate;
  points: PointObservation[];
  raison: RaisonObservations | null;
}
/** Métrique avec son IC 95 % ; IC `null` : pas de conclusion possible. */
export interface Metrique {
  valeur: number;
  ic_bas: number | null;
  ic_haut: number | null;
}
export interface ScoreSource {
  source: string;
  n: number;
  statut: "ok" | "insufficient_data" | "sans_ic";
  /** Vrai seulement avec IC et P(meilleur) : sinon la source n'est pas classée. */
  classee: boolean;
  mae: Metrique;
  rmse: Metrique;
  biais: Metrique;
  p_meilleur: number | null;
}
export interface CelluleScores {
  variable: string;
  unite: string;
  lead_bin: string;
  fenetre: "30j" | "90j" | "cumul";
  periode_debut: ISODate;
  periode_fin: ISODate;
  n_instants: number | null;
  /** Triées par code source : ce n'est pas un classement. */
  sources: ScoreSource[];
}
export interface Scores {
  disponible: boolean;
  /** Non nul si `disponible` est faux. */
  raison: string | null;
  paires: number;
  cellules: CelluleScores[];
}
export interface CandidatSelection {
  source: string;
  n: number;
  mae: number | null;
  mae_ic_bas: number | null;
  mae_ic_haut: number | null;
  p_meilleur: number | null;
  /** Décisions au score `ets` (pluie, #257) : ETS et différence au premier (premier − source). */
  ets?: number | null;
  d_ets?: number | null;
  d_ets_ic_bas?: number | null;
  d_ets_ic_haut?: number | null;
  p_bh?: number | null;
}
export interface Decision {
  variable: string;
  lead_bin: string;
  fenetre: "30j" | "90j" | "cumul";
  statut: "selected" | "tied" | "insufficient_data";
  /** `mae` : plus petit = meilleur ; `ets` (pluie) : plus grand = meilleur, au `seuil` en mm. */
  score?: "mae" | "ets";
  seuil?: number | null;
  /** Code de la source retenue ; `null` sauf si `statut` vaut `selected`. */
  source: string | null;
  p_meilleur: number | null;
  candidats: CandidatSelection[];
  motif: string;
  periode_debut: ISODate;
  periode_fin: ISODate;
  decide_le: ISODate;
  valide_jusqu_au: ISODate;
  algorithm_version: string;
  expiree: boolean;
}
export interface Selections {
  disponible: boolean;
  raison: string | null;
  decisions: Decision[];
}
export type ModeMeteo =
  | "source_retenue"
  | "mediane_indiscernables"
  | "mediane_toutes";
export interface PointMeteo {
  t: ISODate;
  v: number;
  lead_bin: string;
  statut: "selected" | "tied" | "insufficient_data" | null;
  expiree: boolean;
  mode: ModeMeteo;
  sources: string[];
  repli: string | null;
  /** Valeur de chaque source à cet instant (accord des sources) ; absent tant que non déployé. */
  valeurs?: { source: string; v: number }[];
}
export interface SerieAPartMeteo {
  source: string;
  modele: string | null;
  collecte_le: ISODate;
  points: { t: ISODate; v: number }[];
}
export interface VariableMeteo {
  variable: string;
  unite: string;
  points: PointMeteo[];
  decisions: Record<string, Decision>;
  a_part: SerieAPartMeteo[];
  exclues: { source: string; raison: string }[];
}
export interface Meteo {
  lieu: string;
  fenetre: "30j" | "90j" | "cumul";
  genere_le: ISODate;
  variables: VariableMeteo[];
}
export interface Endpoints {
  sante: Sante;
  sources: Source[];
  stations: Station[];
  lieux: Lieu[];
  variables: Variable[];
  previsions: Previsions;
  observations: Observations;
  scores: Scores;
  selections: Selections;
  meteo: Meteo;
}
