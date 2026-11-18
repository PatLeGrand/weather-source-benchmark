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
export interface Scores {
  disponible: false;
  raison: string;
  paires: number;
}
export interface Endpoints {
  sante: Sante;
  sources: Source[];
  lieux: Lieu[];
  variables: Variable[];
  previsions: Previsions;
  scores: Scores;
}
