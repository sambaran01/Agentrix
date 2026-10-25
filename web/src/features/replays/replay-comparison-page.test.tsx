import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  MAX_REGRESSION_ARTIFACT_BYTES,
  type ComparisonStatus,
} from "./regression-artifact";
import { replayComparisonRoutes } from "./routes";

const regressionId = "018f2f5e-7b1a-7abc-8def-0123456789ab";

afterEach(() => vi.restoreAllMocks());

function artifact(status: ComparisonStatus = "MATCH") {
  return {
    regression_schema_version: 1,
    artifact_id: regressionId,
    result: {
      regression_id: regressionId,
      source_recording_id: "recording-7",
      source_run_id: "run-23",
      replay_id: "replay-11",
      agent_identifier: "trusted-example",
      status,
      evidence: [
        {
          category: "managed_interactions",
          status: status === "MATCH" ? "MATCH" : "DIFFERENT",
          required: true,
          provenance: "Compared against the local M2 source recording.",
        },
        {
          category: "assertions",
          status: "UNAVAILABLE",
          required: false,
          provenance: "Assertions are not evaluated by strict replay.",
        },
      ],
      differences: [
        {
          category: "agent_output",
          code: "json_value_changed",
          path: "/safe_field",
          message: "The output differs. <img src=x onerror=alert(1)>",
        },
      ],
      unavailable_evidence: ["assertions", "final_state"],
      started_at: "2026-10-25T10:00:00Z",
      ended_at: "2026-10-25T10:00:01Z",
      diagnostics: [{ code: "output_diff", message: "Output evidence differs." }],
    },
  };
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/replays/compare"]}>
      <Routes>
        {replayComparisonRoutes.routes.map((route) => (
          <Route key={route.path} path={route.path} element={route.element} />
        ))}
      </Routes>
    </MemoryRouter>,
  );
}

async function importArtifact(value: unknown, filename = "regression.json") {
  const file = new File([JSON.stringify(value)], filename, { type: "application/json" });
  await userEvent.upload(screen.getByLabelText("Regression artifact JSON file"), file);
}

describe("local replay comparison import", () => {
  it("shows a clear empty state and explains the local M2 artifact boundary", () => {
    renderPage();
    expect(screen.getByRole("heading", { name: "Replay comparison" })).toBeInTheDocument();
    expect(screen.getByText(/local M2 regression artifact/i)).toBeInTheDocument();
    expect(screen.getByText(/does not merge with durable workflow traces/i)).toBeInTheDocument();
    expect(within(screen.getByRole("region", { name: "Local artifact import" }))
      .getByRole("heading", { name: "Choose a regression artifact" })).toBeInTheDocument();
  });

  it.each(["MATCH", "REGRESSION", "DIVERGED", "UNAVAILABLE", "ERROR"] as const)(
    "renders %s outcome with source, replay, and evidence provenance",
    async (status) => {
      renderPage();
      await importArtifact(artifact(status));
      expect(await screen.findByRole("status", { name: status })).toBeInTheDocument();
      expect(screen.getByText("recording-7")).toBeInTheDocument();
      expect(screen.getByText("run-23")).toBeInTheDocument();
      expect(screen.getByText("replay-11")).toBeInTheDocument();
      expect(screen.getByText("Compared against the local M2 source recording.")).toBeInTheDocument();
    },
  );

  it("shows unavailable assertions and final state instead of treating replay as full re-evaluation", async () => {
    renderPage();
    await importArtifact(artifact("MATCH"));
    expect(await screen.findByText(/unverified local file/i)).toBeInTheDocument();
    const unavailable = await screen.findByRole("region", { name: "Unavailable evidence" });
    expect(within(unavailable).getByText(/assertions/i)).toBeInTheDocument();
    expect(within(unavailable).getByText(/final workflow state/i)).toBeInTheDocument();
    expect(screen.getByText(/not reevaluated/i)).toBeInTheDocument();
    expect(screen.getByText(/direct network calls.*not sandboxed/i)).toBeInTheDocument();
  });

  it("renders comparison messages as text and never interprets imported HTML", async () => {
    renderPage();
    await importArtifact(artifact("REGRESSION"));
    const message = await screen.findByText("The output differs. <img src=x onerror=alert(1)>");
    expect(message.tagName).not.toBe("IMG");
    expect(document.querySelector("img[src='x']")).toBeNull();
  });

  it("rejects malformed JSON and clears the previous report", async () => {
    renderPage();
    await importArtifact(artifact("MATCH"));
    expect(await screen.findByText("recording-7")).toBeInTheDocument();

    const file = new File(["{"], "broken.json", { type: "application/json" });
    fireEvent.change(screen.getByLabelText("Regression artifact JSON file"), {
      target: { files: [file] },
    });
    expect(await screen.findByRole("alert")).toHaveTextContent(/not valid JSON/i);
    expect(screen.queryByText("recording-7")).not.toBeInTheDocument();
  });

  it("rejects oversized files before importing their contents", async () => {
    renderPage();
    const file = new File(["x".repeat(MAX_REGRESSION_ARTIFACT_BYTES + 1)], "large.json", {
      type: "application/json",
    });
    await userEvent.upload(screen.getByLabelText("Regression artifact JSON file"), file);
    expect(await screen.findByRole("alert")).toHaveTextContent(/1 MiB limit/i);
    expect(screen.queryByRole("region", { name: "Regression result" })).not.toBeInTheDocument();
  });

  it("recovers from a rejected artifact by selecting another file", async () => {
    renderPage();
    await importArtifact({ invalid: true }, "bad.json");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    await importArtifact(artifact("MATCH"), "good.json");
    await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
    expect(screen.getByText("recording-7")).toBeInTheDocument();
  });

  it("announces file reading before displaying a validated result", async () => {
    let resolveText: ((text: string) => void) | undefined;
    vi.spyOn(File.prototype, "text").mockImplementation(() => new Promise((resolve) => {
      resolveText = resolve;
    }));
    renderPage();
    const file = new File(["pending"], "regression.json", { type: "application/json" });
    await userEvent.upload(screen.getByLabelText("Regression artifact JSON file"), file);
    expect(screen.getByRole("status")).toHaveTextContent("Reading regression artifact");
    resolveText?.(JSON.stringify(artifact("MATCH")));
    expect(await screen.findByText("recording-7")).toBeInTheDocument();
  });

  it("clears a pending read when a replacement file is rejected for size", async () => {
    let resolveText: ((text: string) => void) | undefined;
    vi.spyOn(File.prototype, "text").mockImplementation(() => new Promise((resolve) => {
      resolveText = resolve;
    }));
    renderPage();
    const input = screen.getByLabelText("Regression artifact JSON file");
    const pendingFile = new File(["pending"], "pending.json", { type: "application/json" });
    await userEvent.upload(input, pendingFile);
    expect(screen.getByRole("status")).toHaveTextContent("Reading regression artifact");

    const oversized = new File(["x".repeat(MAX_REGRESSION_ARTIFACT_BYTES + 1)], "large.json", {
      type: "application/json",
    });
    await userEvent.upload(input, oversized);
    expect(await screen.findByRole("alert")).toHaveTextContent(/1 MiB limit/i);
    expect(screen.queryByText("Reading regression artifact")).not.toBeInTheDocument();
    resolveText?.(JSON.stringify(artifact("MATCH")));
    expect(screen.queryByText("recording-7")).not.toBeInTheDocument();
  });
});
