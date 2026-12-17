interface StateProps {
  error?: string;
  retry?: () => void;
  empty?: string;
  loading?: string;
  /** `tableau` : bandeau compact ; `points` : carte de l'appli météo. */
  variant?: "tableau" | "points";
}

const CLASSES = {
  tableau: { bloc: "state", erreur: "state-error", bouton: "text-button" },
  points: { bloc: "meteo-state", erreur: "", bouton: "meteo-btn" },
} as const;

/** État d'attente, d'erreur (avec « Réessayer ») ou d'absence de données. */
export function State({
  error,
  retry,
  empty,
  loading = "Chargement des données…",
  variant = "tableau",
}: StateProps) {
  const c = CLASSES[variant];
  const message = error ?? empty ?? loading;
  return (
    <div
      className={error && c.erreur ? `${c.bloc} ${c.erreur}` : c.bloc}
      role={error ? "alert" : "status"}
    >
      {variant === "points" ? <p>{message}</p> : message}
      {error && retry && (
        <button type="button" className={c.bouton} onClick={retry}>
          Réessayer
        </button>
      )}
    </div>
  );
}
