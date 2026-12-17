import { ONGLETS, type Onglet } from "../hooks/useOnglet";

/** Barre d'onglets du tableau de bord, collée en haut de l'écran. */
export function Onglets({ actif }: { actif: Onglet }) {
  return (
    <nav className="onglets" aria-label="Sections du tableau de bord">
      <div className="onglets-inner">
        {ONGLETS.map((o) => (
          <a key={o.id} href={`#${o.id}`} aria-current={o.id === actif ? "page" : undefined}>
            {o.label}
          </a>
        ))}
      </div>
    </nav>
  );
}
