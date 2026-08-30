import { createRoot } from "react-dom/client";
import App from "./App";
import { useHolo } from "./store";

// dev/test bridges — expose the APP's store + GestureBus (evaluate() imports
// can double-instantiate modules in Vite dev; DOM + these bridges are truth)
(window as unknown as Record<string, unknown>).__holoAppStore = useHolo;
import { GestureBus } from "./gesture";
(window as unknown as Record<string, unknown>).__gestureBus = GestureBus;

createRoot(document.getElementById("root")!).render(<App />);
