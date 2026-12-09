import type { StatutSource } from "../types";

interface StatusProps {
  status: StatutSource;
  label?: string;
}

const statusLabels: Record<StatutSource, string> = {
  ok: "À jour",
  retard: "En retard",
  erreur: "Incident",
  inconnu: "Inconnu",
};
export function Status({ status, label }: StatusProps) {
  return (
    <span className={`status ${status}`}>
      <span className="dot" />
      {label ?? statusLabels[status]}
    </span>
  );
}
