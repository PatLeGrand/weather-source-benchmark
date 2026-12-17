import { unitLabel } from "../data";
import type { ForecastView } from "../hooks/useForecastView";
import type { Resource } from "../hooks/useResource";

interface SelecteursProps {
  view: ForecastView;
  variables: Resource<"variables">;
  /** Lieux proposés ; absent, le choix du lieu n'est pas affiché. */
  places?: Resource<"lieux">;
}

/** Lieu, variable et horizon : un seul choix, partagé par les onglets Prévisions et Scores. */
export function Selecteurs({ view, variables, places }: SelecteursProps) {
  const { place, variable, heures, setSelectedPlace, setSelectedVariable, setHeures } = view;
  return (
    <div className="selectors">
      {places && (
        <label>
          Lieu
          <select
            value={place}
            onChange={(event) => setSelectedPlace(event.target.value)}
            disabled={!places.data?.length}
          >
            {places.data?.map((item) => (
              <option key={item.code} value={item.code}>
                {item.nom}
              </option>
            )) ?? <option value={place}>Chargement…</option>}
          </select>
        </label>
      )}
      <label>
        Variable
        <select
          value={variable}
          onChange={(event) => setSelectedVariable(event.target.value)}
          disabled={!variables.data?.length}
        >
          {variables.data?.map((item) => (
            <option key={item.code} value={item.code}>
              {item.nom} ({unitLabel(item.unite)})
            </option>
          )) ?? <option value={variable}>Chargement…</option>}
        </select>
      </label>
      <label>
        Horizon
        <select value={heures} onChange={(event) => setHeures(Number(event.target.value))}>
          <option value={48}>48 h</option>
          <option value={72}>72 h</option>
          <option value={120}>5 jours (120 h)</option>
        </select>
      </label>
    </div>
  );
}
