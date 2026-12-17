import { useEffect, useState } from "react";

/** Onglets du tableau de bord, dans l'ordre de la barre ; le premier est celui par défaut. */
export const ONGLETS = [
  { id: "verdict", label: "Qui croire ?" },
  { id: "previsions", label: "Prévisions" },
  { id: "scores", label: "Scores" },
  { id: "coulisses", label: "Coulisses" },
] as const;

export type Onglet = (typeof ONGLETS)[number]["id"];

/** Onglet désigné par `#id` ; adresse sans ancre : le premier. Autre ancre : `null` (inchangé). */
export function ongletDuHash(hash: string): Onglet | null {
  const id = hash.replace(/^#/, "");
  if (id === "") return ONGLETS[0].id;
  return ONGLETS.find((o) => o.id === id)?.id ?? null;
}

/** Onglet actif, porté par l'adresse : lien partageable et bouton Retour du navigateur. */
export function useOnglet(): Onglet {
  const [onglet, setOnglet] = useState<Onglet>(
    () => ongletDuHash(window.location.hash) ?? ONGLETS[0].id,
  );
  useEffect(() => {
    const suivre = () => {
      const o = ongletDuHash(window.location.hash);
      if (o) {
        setOnglet(o);
        window.scrollTo?.(0, 0);
      }
    };
    window.addEventListener("hashchange", suivre);
    return () => window.removeEventListener("hashchange", suivre);
  }, []);
  return onglet;
}
