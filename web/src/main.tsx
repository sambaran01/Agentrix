import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { ConsoleApp } from "@/app/console-app";
import { appRouteModules } from "@/app/route-modules";

const root = document.getElementById("root");
if (!root) throw new Error("The Agentrix console root element is missing.");

createRoot(root).render(
  <StrictMode>
    <ConsoleApp modules={appRouteModules} />
  </StrictMode>,
);
