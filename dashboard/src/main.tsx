import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./app";
import { Guard } from "./guard";
import "./style.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Guard>
      <App />
    </Guard>
  </StrictMode>,
);
