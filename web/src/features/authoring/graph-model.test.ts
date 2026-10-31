import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  addDependency,
  createDataReference,
  getAutoPosition,
  getNonOverlappingPosition,
  loadWorkflowGraph,
  removeDependency,
  serializeGraphSteps,
  sortGraphNodes,
  validateDependencyGraph,
  type EditableGraphNode,
} from "@/features/authoring/graph-model";
import { api } from "@/lib/api";

const nodes: EditableGraphNode[] = [
  { step_id: "c", name: "C", ordinal: 2, depends_on: ["a"] },
  { step_id: "a", name: "A", ordinal: 0, depends_on: [] },
  { step_id: "b", name: "B", ordinal: 1, depends_on: [] },
];

describe("workflow graph model", () => {
  it("creates explicit versioned references without interpreting legacy strings", () => {
    expect(createDataReference({ kind: "step_output", step_id: "source-1", path: ["result", "text"] }, "string"))
      .toEqual({ $agentrix_ref: { version: 1, source: { kind: "step_output", step_id: "source-1", path: ["result", "text"] }, expected_type: "string" } });
  });

  it("keeps a stable ordinal order, preserving input order for ties", () => {
    expect(sortGraphNodes([
      { ...nodes[1]!, ordinal: 0 },
      { ...nodes[2]!, ordinal: 0 },
      nodes[0]!,
    ]).map((node) => node.step_id)).toEqual(["a", "b", "c"]);
  });

  it("adds and removes dependencies without mutating the input graph", () => {
    const graph = loadWorkflowGraph(nodes);
    const changed = addDependency(graph, "c", "b");
    expect(changed.find((node) => node.step_id === "c")?.depends_on).toEqual(["a", "b"]);
    expect(graph.find((node) => node.step_id === "c")?.depends_on).toEqual(["a"]);
    expect(removeDependency(changed, "c", "a").find((node) => node.step_id === "c")?.depends_on)
      .toEqual(["b"]);
  });

  it("rejects self edges and cycles", () => {
    const graph = loadWorkflowGraph(nodes);
    expect(() => addDependency(graph, "a", "a")).toThrow(/itself/i);
    expect(() => addDependency(graph, "a", "c")).toThrow(/cycle/i);
  });

  it("rejects unknown nodes and duplicate edges", () => {
    const graph = loadWorkflowGraph(nodes);
    expect(() => addDependency(graph, "missing", "a")).toThrow(/unknown step/i);
    expect(() => addDependency(graph, "c", "missing")).toThrow(/unknown step/i);
    expect(() => addDependency(graph, "c", "a")).toThrow(/already exists/i);
  });

  it("serializes explicit roots as empty dependency lists", () => {
    expect(serializeGraphSteps(loadWorkflowGraph(nodes)).map(({ step_id, depends_on }) => ({ step_id, depends_on })))
      .toEqual([
        { step_id: "a", depends_on: [] },
        { step_id: "b", depends_on: [] },
        { step_id: "c", depends_on: ["a"] },
      ]);
  });

  it("loads omitted dependencies as the legacy ordinal chain and preserves explicit roots", () => {
    const legacy = loadWorkflowGraph([
      { step_id: "second", name: "Second", ordinal: 1 },
      { step_id: "first", name: "First", ordinal: 0 },
    ]);
    expect(legacy.map((node) => [node.step_id, node.depends_on])).toEqual([
      ["first", []],
      ["second", ["first"]],
    ]);
    expect(loadWorkflowGraph([{ step_id: "root", name: "Root", ordinal: 0, depends_on: [] }])[0]?.depends_on)
      .toEqual([]);
  });

  it("rejects mixed legacy and explicit dependency presence", () => {
    expect(() => loadWorkflowGraph([
      { step_id: "root", name: "Root", ordinal: 0, depends_on: [] },
      { step_id: "child", name: "Child", ordinal: 1 },
    ])).toThrow(/mixed dependency field presence/i);
  });

  it("places new nodes in graph coordinates without overlapping existing nodes", () => {
    const existing = [
      { ...nodes[1]!, position: { x: 100, y: 100 } },
      { ...nodes[2]!, position: { x: 100, y: 100 } },
    ];
    expect(getAutoPosition(existing, "a")).toEqual({ x: 380, y: 100 });
    expect(getAutoPosition([], null, { x: 240, y: 180 })).toEqual({ x: 240, y: 180 });
  });

  it("moves a pointer drop to the nearest free grid position", () => {
    const existing = [{ ...nodes[1]!, position: { x: 100, y: 100 } }];
    expect(getNonOverlappingPosition(existing, { x: 120, y: 110 })).toEqual({ x: 120, y: 254 });
    expect(getNonOverlappingPosition(existing, { x: 700, y: 500 })).toEqual({ x: 700, y: 500 });
  });

  it("reports imported dangling, duplicate, and cyclic dependency edges", () => {
    expect(validateDependencyGraph([
      { step_id: "a", name: "A", ordinal: 0, depends_on: ["b"] },
      { step_id: "b", name: "B", ordinal: 1, depends_on: ["a", "missing"] },
      { step_id: "c", name: "C", ordinal: 2, depends_on: [] },
      { step_id: "c", name: "Duplicate", ordinal: 3, depends_on: [] },
    ])).toEqual(expect.arrayContaining([
      expect.objectContaining({ nodeId: "c", code: "duplicate_id" }),
      expect.objectContaining({ nodeId: "b", code: "missing_dependency" }),
      expect.objectContaining({ nodeId: "a", code: "cycle" }),
      expect.objectContaining({ nodeId: "b", code: "cycle" }),
    ]));
  });
});

describe("workflow authoring API", () => {
  beforeEach(() => vi.stubGlobal("fetch", vi.fn()));

  it("uses the same-origin API and serializes graph-mode dependencies", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(new Response(JSON.stringify({ id: "run-1" }), { status: 201 }));
    const request = {
      name: "flow",
      input: {},
      steps: serializeGraphSteps(loadWorkflowGraph(nodes)).map((node) => ({
        id: node.step_id,
        depends_on: [...node.depends_on],
        name: node.name,
        handler_id: "handler",
        input: {},
        retry_policy: {
          max_attempts: 1,
          initial_delay_ms: 1000,
          max_delay_ms: 1000,
          backoff_multiplier_milli: 1000,
          jitter_percent: 0,
          retryable_error_categories: [],
        },
      })),
    };
    await api.createWorkflow(request, "b".repeat(64));
    const [url, options] = vi.mocked(fetch).mock.calls[0] ?? [];
    expect(url).toBe("/api/v1/workflows");
    expect(options).toMatchObject({ method: "POST", credentials: "include", cache: "no-store" });
    expect(new Headers(options?.headers).get("X-Agentrix-CSRF")).toBe("b".repeat(64));
    expect(new Headers(options?.headers).has("Authorization")).toBe(false);
    expect(JSON.parse(String(options?.body)).steps[0]).toMatchObject({ id: "a", depends_on: [] });
  });

  it("loads persisted graphs and bounds handler pagination", async () => {
    vi.mocked(fetch)
      .mockResolvedValueOnce(new Response(JSON.stringify({ workflow_id: "run/1", nodes: [] })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ items: ["handler"], limit: 10, offset: 20 })));
    await api.getWorkflowGraph("run/1");
    await api.listWorkflowHandlers({ limit: 10, offset: 20 });
    expect(vi.mocked(fetch).mock.calls[0]?.[0]).toBe("/api/v1/workflows/run%2F1/graph");
    expect(vi.mocked(fetch).mock.calls[0]?.[1]).toMatchObject({ credentials: "omit", cache: "no-store" });
    expect(vi.mocked(fetch).mock.calls[1]?.[0]).toBe("/api/v1/workflow-handlers?limit=10&offset=20");
    expect(() => api.listWorkflowHandlers({ limit: 101 })).toThrow(RangeError);
    expect(() => api.listWorkflowHandlers({ offset: 1_000_001 })).toThrow(RangeError);
  });
});
