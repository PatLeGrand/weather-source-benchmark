interface StateProps {
  error?: string;
  retry?: () => void;
  empty?: string;
}

export function State({ error, retry, empty }: StateProps) {
  return (
    <div
      className={`state ${error ? "state-error" : ""}`}
      role={error ? "alert" : "status"}
    >
      {error ?? empty ?? "Chargement des données…"}
      {error && retry && (
        <button className="text-button" onClick={retry}>
          Réessayer
        </button>
      )}
    </div>
  );
}
