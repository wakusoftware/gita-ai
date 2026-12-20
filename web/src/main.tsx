import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { Startup } from "./Startup";
import "./styles.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Startup>
      <App />
    </Startup>
  </StrictMode>,
);
