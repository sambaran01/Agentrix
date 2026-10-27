import { describe, expect, it } from "vitest";

import {
  MAX_REGRESSION_ARTIFACT_BYTES,
  parseRegressionArtifact,
} from "@/features/replays/regression-artifact";

const regressionId = "c5b775bf-c4a2-43cd-9c80-3e9b441dce50";

interface ArtifactFixture {
  regression_schema_version: number;
  artifact_id: string;
  result: {
    regression_id: string;
    source_recording_id: string | null;
    source_run_id: string | null;
    replay_id: string | null;
    agent_identifier: string | null;
    status: string;
    evidence: Array<{ category: string; status: string; required: boolean; provenance: string }>;
    differences: Array<{ category: string; code: string; path: string | null; message: string }>;
    unavailable_evidence: string[];
    started_at: string;
    ended_at: string;
    diagnostics: Array<{ code: string; message: string }>;
  };
}

function artifact(status: string = "MATCH"): ArtifactFixture {
  return {
    regression_schema_version: 1,
    artifact_id: regressionId,
    result: {
      regression_id: regressionId,
      source_recording_id: "recording-1",
      source_run_id: "run-1",
      replay_id: "replay-1",
      agent_identifier: "safe-example-agent",
      status,
      evidence: [
        {
          category: "managed_interactions",
          status: "MATCH",
          required: true,
          provenance: "Strict replay consumed the recorded managed calls.",
        },
        {
          category: "agent_output",
          status: "MATCH",
          required: true,
          provenance: "Value-free comparison outcome from the SDK.",
        },
        {
          category: "assertions",
          status: "UNAVAILABLE",
          required: false,
          provenance: "Assertions are not reevaluated during strict replay.",
        },
        {
          category: "final_state",
          status: "UNAVAILABLE",
          required: false,
          provenance: "The recording does not include state transitions.",
        },
      ],
      differences: [],
      unavailable_evidence: ["assertions", "final_state"],
      started_at: "2026-10-25T08:00:00Z",
      ended_at: "2026-10-25T08:00:01.250000+00:00",
      diagnostics: [],
    },
  };
}

describe("parseRegressionArtifact", () => {
  it.each(["MATCH", "REGRESSION", "DIVERGED", "UNAVAILABLE", "ERROR"])(
    "accepts a version 1 %s result and preserves unavailable evidence",
    (status) => {
      const parsed = parseRegressionArtifact(JSON.stringify(artifact(status)));

      expect(parsed.regression_schema_version).toBe(1);
      expect(parsed.artifact_id).toBe(regressionId);
      expect(parsed.result.status).toBe(status);
      expect(parsed.result.evidence.find(({ category }) => category === "assertions")?.status)
        .toBe("UNAVAILABLE");
      expect(parsed.result.evidence.find(({ category }) => category === "final_state")?.status)
        .toBe("UNAVAILABLE");
    },
  );

  it("accepts only bounded, value-free difference metadata", () => {
    const value = artifact("REGRESSION");
    value.result.differences = [{
      category: "agent_output",
      code: "value_changed",
      path: "/account/[REDACTED]",
      message: "JSON values differ.",
    }];

    const parsed = parseRegressionArtifact(JSON.stringify(value));
    expect(parsed.result.differences[0]).toMatchObject({
      code: "value_changed",
      path: "/account/[REDACTED]",
      message: "JSON values differ.",
    });
    expect(() => parseRegressionArtifact(JSON.stringify({
      ...value,
      result: { ...value.result, differences: [{ ...value.result.differences[0], value: "secret" }] },
    }))).toThrow(/unknown field/i);
  });

  it("accepts a typed SDK artifact with empty evidence without inventing categories", () => {
    const value = artifact();
    value.result.evidence = [];
    value.result.unavailable_evidence = [];
    const parsed = parseRegressionArtifact(JSON.stringify(value));
    expect(parsed.result.status).toBe("MATCH");
    expect(parsed.result.evidence).toEqual([]);
  });

  it("rejects a category marked MATCH and unavailable at the same time", () => {
    const value = artifact();
    value.result.unavailable_evidence = ["managed_interactions"];
    expect(() => parseRegressionArtifact(JSON.stringify(value)))
      .toThrow(/must have an UNAVAILABLE status/i);
  });


  it("counts Unicode code points like the Python producer when enforcing string limits", () => {
    const value = artifact("REGRESSION");
    const pathAtLimit = "😀".repeat(512);
    value.result.differences = [{
      category: "agent_output",
      code: "value_changed",
      path: pathAtLimit,
      message: "JSON values differ.",
    }];
    expect(parseRegressionArtifact(JSON.stringify(value)).result.differences[0]?.path)
      .toBe(pathAtLimit);

    value.result.differences[0]!.path = "😀".repeat(513);
    expect(() => parseRegressionArtifact(JSON.stringify(value))).toThrow();
  });

  it("rejects malformed JSON and content larger than one MiB", () => {
    expect(() => parseRegressionArtifact("{" )).toThrow(/valid JSON/i);
    expect(() => parseRegressionArtifact(" ".repeat(MAX_REGRESSION_ARTIFACT_BYTES + 1)))
      .toThrow(/1 MiB/i);
  });

  it.each([
    ["unsupported version", (value: ReturnType<typeof artifact>) => ({ ...value, regression_schema_version: 2 })],
    ["unknown envelope field", (value: ReturnType<typeof artifact>) => ({ ...value, extra: true })],
    ["unknown result field", (value: ReturnType<typeof artifact>) => ({ ...value, result: { ...value.result, prompt: "private" } })],
    ["missing result field", (value: ReturnType<typeof artifact>) => {
      const result: Record<string, unknown> = { ...value.result };
      delete result.evidence;
      return { ...value, result };
    }],
    ["noncanonical artifact UUID", (value: ReturnType<typeof artifact>) => ({ ...value, artifact_id: regressionId.toUpperCase() })],
    ["mismatched result UUID", (value: ReturnType<typeof artifact>) => ({ ...value, result: { ...value.result, regression_id: "f5319d94-9f16-417c-9cd0-702fa255c530" } })],
    ["unknown comparison status", (value: ReturnType<typeof artifact>) => ({ ...value, result: { ...value.result, status: "SUCCESS" } })],
    ["invalid timestamp", (value: ReturnType<typeof artifact>) => ({ ...value, result: { ...value.result, started_at: "yesterday" } })],
    ["oversized message", (value: ReturnType<typeof artifact>) => ({ ...value, result: { ...value.result, diagnostics: [{ code: "x", message: "x".repeat(513) }] } })],
    ["oversized evidence list", (value: ReturnType<typeof artifact>) => ({
      ...value,
      result: {
        ...value.result,
        evidence: Array.from({ length: 101 }, () => value.result.evidence[0]!),
      },
    })],
  ])("rejects %s", (_name, mutate: (value: ArtifactFixture) => unknown) => {
    expect(() => parseRegressionArtifact(JSON.stringify(mutate(artifact())))).toThrow();
  });

  it("rejects non-finite numbers produced by JSON numeric overflow", () => {
    const input = JSON.stringify(artifact()).replace('"regression_schema_version":1', '"regression_schema_version":1e999');
    expect(() => parseRegressionArtifact(input)).toThrow(/finite/i);
  });

  it("rejects a regression duration with an end timestamp before the start", () => {
    const value = artifact();
    value.result.ended_at = "2026-10-25T07:59:59Z";
    expect(() => parseRegressionArtifact(JSON.stringify(value))).toThrow(/end.*before.*start/i);
  });
});
