import React, { lazy, Suspense } from "react";
import ReactDOM from "react-dom/client";
import ErrorBoundary from "./ErrorBoundary";
import MissionControl from "./MissionControl";
import "./styles.css";

const Hologram = lazy(() => import("./App"));
const params = new URLSearchParams(window.location.search);
// Preserve the original hologram harness and all existing simulated test scenes.
const wantsHologram = params.get("view") === "holo" || params.get("simulate") === "1";
document.title = wantsHologram ? "Starlight Engine — Hologram" : "Starlight Engine — Mission Control";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ErrorBoundary>
      {wantsHologram ? <Suspense fallback={<p role="status">Loading the hologram…</p>}><Hologram /></Suspense>
        : <MissionControl />}
    </ErrorBoundary>
  </React.StrictMode>
);
