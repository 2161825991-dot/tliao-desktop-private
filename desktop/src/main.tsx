import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { installProductionUiGuards } from "./security";
import "./styles.css";

installProductionUiGuards();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
