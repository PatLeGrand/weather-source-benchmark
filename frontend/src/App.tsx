import { useEffect, useState, useSyncExternalStore } from "react";
import { mockStore } from "./api";
import { leadBinForHorizon } from "./data";
import { useForecastView } from "./hooks/useForecastView";
import { useResource } from "./hooks/useResource";
import { useTheme } from "./hooks/useTheme";
import { DisagreementSection } from "./sections/DisagreementSection";
import { ForecastSection } from "./sections/ForecastSection";
import { Footer } from "./sections/Footer";
import { Header } from "./sections/Header";
import { HealthSection } from "./sections/HealthSection";
import { PipelineSection } from "./sections/PipelineSection";
import { ScoresSection } from "./sections/ScoresSection";
import { SourcesSection } from "./sections/SourcesSection";

export default function App() {
  const { theme, cycle } = useTheme();
  const isMock = useSyncExternalStore(
    mockStore.subscribe,
    mockStore.getSnapshot,
  );
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const interval = setInterval(() => setNow(Date.now()), 60_000);
    return () => clearInterval(interval);
  }, []);
  const health = useResource("sante");
  const sources = useResource("sources");
  const stations = useResource("stations");
  const places = useResource("lieux");
  const variables = useResource("variables");
  const view = useForecastView(places.data, variables.data, sources.data);
  // Scores et décisions : variable et tranche d'échéance de l'horizon choisi.
  const scoresQuery = new URLSearchParams({
    variable: view.variable,
    lead_bin: leadBinForHorizon(view.heures),
  }).toString();
  const scores = useResource("scores", scoresQuery);
  const selections = useResource("selections", scoresQuery);
  // État global de la station et des scores : sans filtre de variable ni d'échéance,
  // pour ne pas dépendre de la vue choisie (fenêtre cumul : réponse plus légère).
  const etatScores = useResource("scores", "fenetre=cumul");

  return (
    <>
      <a className="skip-link" href="#previsions">
        Aller aux prévisions
      </a>
      <Header isMock={isMock} theme={theme} cycle={cycle} />
      <main>
        <HealthSection health={health} scores={etatScores} now={now} />

        <SourcesSection sources={sources} stations={stations} now={now} />

        <ForecastSection
          view={view}
          places={places}
          variables={variables}
          now={now}
        />

        <div className="insights-grid insights-grid-single">
          <DisagreementSection view={view} now={now} />
        </div>

        <ScoresSection
          scores={scores}
          selections={selections}
          variable={view.variable}
          heures={view.heures}
          names={view.names}
        />

        <PipelineSection sources={sources} scores={etatScores} />
      </main>
      <Footer />
    </>
  );
}
