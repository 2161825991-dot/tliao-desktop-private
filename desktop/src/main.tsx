import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { installProductionUiGuards } from "./security";
import {
  installFrontendStartupDiagnostics,
  markFrontendReady,
  reportFrontendStartupFailure,
} from "./startupDiagnostics";
import "./styles.css";

installFrontendStartupDiagnostics();
installProductionUiGuards();

void import("./App")
  .then(({ default: App }) => {
    createRoot(document.getElementById("root")!).render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
    window.requestAnimationFrame(markFrontendReady);
  })
  .catch(reportFrontendStartupFailure);
