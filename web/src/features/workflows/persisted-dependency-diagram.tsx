import { useMemo, useRef, useState } from "react";
import type { WorkflowGraphNode } from "@/lib/types";

type GraphPosition = { node: WorkflowGraphNode; x: number; y: number; level: number };

function layoutPersistedGraph(nodes: WorkflowGraphNode[]): { positions: GraphPosition[]; width: number; height: number } {
  const byId = new Map(nodes.map((node) => [node.step_id, node]));
  const levels = new Map<string, number>();
  const visiting = new Set<string>();
  const levelOf = (stepId: string): number => {
    const known = levels.get(stepId);
    if (known !== undefined) return known;
    if (visiting.has(stepId)) return 0;
    visiting.add(stepId);
    const node = byId.get(stepId);
    const level = node
      ? node.depends_on.reduce((max, dependencyId) =>
          byId.has(dependencyId) ? Math.max(max, levelOf(dependencyId) + 1) : max, 0)
      : 0;
    visiting.delete(stepId);
    levels.set(stepId, level);
    return level;
  };
  for (const node of nodes) levelOf(node.step_id);

  const columns = new Map<number, WorkflowGraphNode[]>();
  for (const node of nodes) {
    const level = levels.get(node.step_id) ?? 0;
    const column = columns.get(level) ?? [];
    column.push(node);
    columns.set(level, column);
  }
  for (const column of columns.values()) column.sort((left, right) => left.ordinal - right.ordinal);

  const positions = [...columns.entries()].flatMap(([level, column]) =>
    column.map((node, index) => ({ node, level, x: 24 + level * 260, y: 24 + index * 104 })),
  );
  const width = Math.max(640, 48 + ((Math.max(0, ...columns.keys()) + 1) * 260));
  const height = Math.max(180, 48 + Math.max(0, ...[...columns.values()].map((column) => column.length)) * 104);
  return { positions, width, height };
}

export function PersistedDependencyDiagram({
  nodes,
  statuses,
  selectedNodeId,
  onSelectNode,
}: {
  nodes: WorkflowGraphNode[];
  statuses: ReadonlyMap<string, string>;
  selectedNodeId: string | null;
  onSelectNode: (node: WorkflowGraphNode) => void;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const layout = useMemo(() => layoutPersistedGraph(nodes), [nodes]);
  const [zoom, setZoom] = useState(1);
  const positions = new Map(layout.positions.map((position) => [position.node.step_id, position]));

  function fitToView() {
    const viewport = viewportRef.current;
    if (!viewport) return;
    const widthScale = (viewport.clientWidth - 24) / layout.width;
    const heightScale = (viewport.clientHeight - 24) / layout.height;
    setZoom(Math.max(0.01, Math.min(1, widthScale, heightScale)));
    viewport.scrollLeft = 0;
    viewport.scrollTop = 0;
  }

  return (
    <div className="authoring-graph wf-execution-graph">
      <div className="wf-execution-graph__toolbar" aria-label="Dependency graph controls">
        <button type="button" className="wf-button wf-button--quiet" aria-label="Zoom out dependency graph" onClick={() => setZoom((value) => Math.max(0.01, Math.round((value - 0.15) * 100) / 100))} disabled={zoom <= 0.01}>−</button>
        <span aria-live="polite">{Math.round(zoom * 100)}%</span>
        <button type="button" className="wf-button wf-button--quiet" aria-label="Zoom in dependency graph" onClick={() => setZoom((value) => Math.min(2, Math.round((value + 0.15) * 100) / 100))} disabled={zoom >= 2}>+</button>
        <button type="button" className="wf-button wf-button--quiet" onClick={fitToView}>Fit to view</button>
        <span className="wf-muted">Scroll to pan · nodes and edges come from the persisted workflow definition.</span>
      </div>
      <div ref={viewportRef} className="authoring-graph__viewport wf-execution-graph__viewport" tabIndex={0} role="region" aria-label="Scrollable dependency diagram">
        <svg role="group" aria-label="Persisted dependency diagram" viewBox={`0 0 ${layout.width} ${layout.height}`} width={Math.round(layout.width * zoom)} height={Math.round(layout.height * zoom)}>
          <defs><marker id="persisted-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto"><path d="M0,0 L8,4 L0,8 Z" /></marker></defs>
          {layout.positions.flatMap(({ node, x, y }) => node.depends_on.map((id) => {
            const from = positions.get(id);
            if (!from) return null;
            const targetY = y + 35;
            const sourceY = from.y + 35;
            return (
              <path className="authoring-graph__edge" key={`${id}:${node.step_id}`} d={`M ${from.x + 208} ${sourceY} C ${from.x + 238} ${sourceY}, ${x - 30} ${targetY}, ${x} ${targetY}`} markerEnd="url(#persisted-arrow)">
                <title>{id} → {node.step_id}</title>
              </path>
            );
          }))}
          {layout.positions.map(({ node, x, y }) => {
            const status = statuses.get(node.step_id) ?? "UNAVAILABLE";
            return (
              <g key={node.step_id} className={`wf-execution-graph__node${selectedNodeId === node.step_id ? " is-selected" : ""}`} transform={`translate(${x} ${y})`} role="button" tabIndex={0} aria-pressed={selectedNodeId === node.step_id} aria-label={`${node.name}, ${status}, ${node.depends_on.length} prerequisites`} onClick={() => onSelectNode(node)} onKeyDown={(event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); onSelectNode(node); } }}>
                <rect width="208" height="70" rx="8" />
                <text x="12" y="24">{node.ordinal}. {node.name.slice(0, 32)}</text>
                <text className="authoring-graph__handler" x="12" y="45">{status.replaceAll("_", " ")}</text>
                <text className="authoring-graph__handler" x="12" y="62">{node.depends_on.length} prerequisite{node.depends_on.length === 1 ? "" : "s"}</text>
              </g>
            );
          })}
        </svg>
      </div>
    </div>
  );
}
