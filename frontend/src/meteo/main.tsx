import React from "react";
import ReactDOM from "react-dom/client";
import "../ui/index.css";
import "./meteo.css";
import MeteoApp from "./MeteoApp";

if (import.meta.env.PROD && "serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    void navigator.serviceWorker.register("/sw-meteo.js", { scope: "/" });
  });
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <MeteoApp />
  </React.StrictMode>,
);
