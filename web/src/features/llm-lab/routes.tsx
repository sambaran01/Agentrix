import type { ConsoleRouteModule } from "@/app/console-app";
import { lazyRouteElement } from "@/app/lazy-route-element";

export const llmLabRoutes: ConsoleRouteModule = {
  id: "llm-lab",
  routes: [
    { path: "/llm-lab", element: lazyRouteElement(() => import("@/features/llm-lab/llm-lab-page").then((module) => ({ default: module.LlmLabPage }))) },
    { path: "/llm-lab/rag", element: lazyRouteElement(() => import("@/features/llm-lab/rag-lab-page").then((module) => ({ default: module.RagLabPage }))) },
    { path: "/llm-lab/prompt-injection", element: lazyRouteElement(() => import("@/features/llm-lab/prompt-injection-page").then((module) => ({ default: module.PromptInjectionPage }))) },
    { path: "/llm-lab/failure-recovery", element: lazyRouteElement(() => import("@/features/llm-lab/failure-recovery-page").then((module) => ({ default: module.FailureRecoveryPage }))) },
  ],
  navigation: [{ label: "LLM Engineering", to: "/llm-lab", section: "Testing" }],
};
