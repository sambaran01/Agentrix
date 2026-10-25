import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { EmptyState, ErrorState, LoadingState, UnavailableState } from "@/components/shared-states";

describe("shared data states", () => {
  it("announces loading state accessibly", () => {
    render(<LoadingState title="Loading workflow" />);
    expect(screen.getByRole("status")).toHaveTextContent("Loading workflow");
  });

  it("renders an explicit empty state", () => {
    render(<EmptyState title="No workflows" />);
    expect(screen.getByText("No workflows")).toBeInTheDocument();
  });

  it("provides a keyboard-accessible retry action", async () => {
    const retry = vi.fn();
    render(<ErrorState title="Coordinator unavailable" onRetry={retry} />);
    screen.getByRole("button", { name: "Retry" }).click();
    expect(retry).toHaveBeenCalledOnce();
  });

  it("distinguishes missing evidence from an empty result", () => {
    render(<UnavailableState title="Queue wait" reason="No persisted queue-wait timestamp." />);
    expect(screen.getByText("Queue wait")).toBeInTheDocument();
    expect(screen.getByText("No persisted queue-wait timestamp.")).toBeInTheDocument();
  });
});
