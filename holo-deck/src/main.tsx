import { createRoot } from "react-dom/client";
import App from "./App";
import { useHolo } from "./store";

// dev/test bridge — exposes the APP's store instance (evaluate() imports can
// double-instantiate modules in Vite dev; the DOM + this bridge are truth)
(window as unknown as Record<string, unknown>).__holoAppStore = useHolo;

createRoot(document.getElementById("root")!).render(<App />);
