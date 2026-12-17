/** Signale des données de démonstration ; rien quand les données sont réelles. */
export function DemoBadge({ visible }: { visible: boolean }) {
  return visible ? (
    <span className="demo-badge">Données de démonstration</span>
  ) : null;
}
