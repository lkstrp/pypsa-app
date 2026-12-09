import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import App from "./App"
import { installEvidence } from "./lib/evidence"
import { initTheme } from "./lib/theme"
import "./index.css"

// The inline script in index.html sets the class before first paint; this takes
// over, keeping the meta theme-color and the OS listener in step.
initTheme()
installEvidence()

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
