import { useEffect, useState, useSyncExternalStore } from "react";
import { mockStore } from "./api";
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
  const places = useResource("lieux");
  const variables = useResource("variables");
  const scores = useResource("scores");
  const view = useForecastView(places.data, variables.data, sources.data);

  return (
    <>
      <a className="skip-link" href="#previsions">
        Aller aux prévisions
      </a>
      <Header isMock={isMock} theme={theme} cycle={cycle} />
      <main>
        <HealthSection health={health} now={now} />

        <SourcesSection sources={sources} now={now} />

        <ForecastSection
          view={view}
          places={places}
          variables={variables}
          now={now}
        />

        <div className="insights-grid">
          <DisagreementSection view={view} now={now} />
          <ScoresSection scores={scores} />
        </div>

        <PipelineSection sources={sources} />
      </main>
      <Footer />
    </>
  );
}
