import { lazy, Suspense, type ComponentType, type ReactNode } from "react";

/** Keep feature page modules out of the initial console bundle until their route is opened. */
export function lazyRouteElement(
  load: () => Promise<{ default: ComponentType }>,
): ReactNode {
  const Page = lazy(load);
  return (
    <Suspense
      fallback={
        <div className="state-panel" role="status" aria-live="polite">
          <span className="state-indicator state-indicator--loading" aria-hidden="true" />
          <div>
            <h2 className="state-title">Loading page</h2>
            <p className="state-copy">Opening the selected Agentrix workspace.</p>
          </div>
        </div>
      }
    >
      <Page />
    </Suspense>
  );
}
