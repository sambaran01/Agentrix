export interface EditableGraphNode {
  step_id: string;
  name: string;
  ordinal: number;
  /** Missing means a legacy ordinal chain; [] is an explicit root. */
  depends_on?: readonly string[];
  /** Editor-only coordinates. Never include these in WorkflowCreateRequest. */
  position?: GraphPosition;
}

export interface GraphPosition {
  x: number;
  y: number;
}

export type DataReferenceSource =
  | { kind: "workflow_input"; path: readonly string[] }
  | { kind: "step_output"; step_id: string; path: readonly string[] };

export function createDataReference(
  source: DataReferenceSource,
  expectedType?: "null" | "boolean" | "number" | "string" | "array" | "object",
): Record<string, unknown> {
  return {
    $agentrix_ref: {
      version: 1,
      source,
      ...(expectedType ? { expected_type: expectedType } : {}),
    },
  };
}

export interface GraphValidationIssue {
  nodeId: string;
  code: "duplicate_id" | "missing_dependency" | "self_dependency" | "duplicate_dependency" | "cycle";
  message: string;
}

const NODE_WIDTH = 220;
const NODE_HEIGHT = 112;
const NODE_GAP_X = 60;
const NODE_GAP_Y = 32;

export function getAutoPosition<T extends EditableGraphNode>(
  nodes: readonly T[],
  anchorId: string | null = null,
  canvasCenter: GraphPosition = { x: 80, y: 80 },
): GraphPosition {
  const anchor = anchorId ? nodes.find((node) => node.step_id === anchorId)?.position : undefined;
  const candidate = anchor
    ? { x: anchor.x + NODE_WIDTH + NODE_GAP_X, y: anchor.y }
    : { ...canvasCenter };
  const overlaps = (point: GraphPosition) => nodes.some((node) => node.position
    && point.x < node.position.x + NODE_WIDTH + NODE_GAP_X
    && point.x + NODE_WIDTH + NODE_GAP_X > node.position.x
    && point.y < node.position.y + NODE_HEIGHT + NODE_GAP_Y
    && point.y + NODE_HEIGHT + NODE_GAP_Y > node.position.y);
  while (overlaps(candidate)) candidate.y += NODE_HEIGHT + NODE_GAP_Y;
  return candidate;
}

/** Keep a pointer drop near its requested graph point without covering existing nodes. */
export function getNonOverlappingPosition<T extends EditableGraphNode>(
  nodes: readonly T[],
  requested: GraphPosition,
): GraphPosition {
  const stepX = NODE_WIDTH + NODE_GAP_X;
  const stepY = NODE_HEIGHT + NODE_GAP_Y;
  const overlaps = (point: GraphPosition) => nodes.some((node) => node.position
    && point.x < node.position.x + stepX
    && point.x + stepX > node.position.x
    && point.y < node.position.y + stepY
    && point.y + stepY > node.position.y);
  if (!overlaps(requested)) return requested;
  for (let radius = 1; radius <= nodes.length + 1; radius += 1) {
    const candidates: GraphPosition[] = [
      { x: requested.x, y: requested.y - stepY * radius },
      { x: requested.x, y: requested.y + stepY * radius },
      { x: requested.x + stepX * radius, y: requested.y },
      { x: requested.x - stepX * radius, y: requested.y },
    ];
    const available = candidates.find((point) => point.x >= 0 && point.y >= 0 && !overlaps(point));
    if (available) return available;
  }
  return getAutoPosition(nodes, null, requested);
}

export function validateDependencyGraph<T extends EditableGraphNode>(nodes: readonly T[]): GraphValidationIssue[] {
  const issues: GraphValidationIssue[] = [];
  const counts = new Map<string, number>();
  for (const node of nodes) counts.set(node.step_id, (counts.get(node.step_id) ?? 0) + 1);
  for (const node of nodes) {
    if ((counts.get(node.step_id) ?? 0) > 1) issues.push({ nodeId: node.step_id, code: "duplicate_id", message: "Node ID is duplicated." });
    const seen = new Set<string>();
    for (const dependency of node.depends_on ?? []) {
      if (dependency === node.step_id) issues.push({ nodeId: node.step_id, code: "self_dependency", message: "A node cannot depend on itself." });
      if (seen.has(dependency)) issues.push({ nodeId: node.step_id, code: "duplicate_dependency", message: "Dependency is duplicated." });
      seen.add(dependency);
      if (!counts.has(dependency)) issues.push({ nodeId: node.step_id, code: "missing_dependency", message: "Dependency points to a node that no longer exists." });
    }
  }

  const byId = new Map(nodes.map((node) => [node.step_id, node]));
  const visiting = new Set<string>();
  const visited = new Set<string>();
  const cycleNodes = new Set<string>();
  const path: string[] = [];
  const visit = (id: string) => {
    if (visiting.has(id)) {
      const start = path.lastIndexOf(id);
      path.slice(start).forEach((cycleId) => cycleNodes.add(cycleId));
      return;
    }
    if (visited.has(id)) return;
    visiting.add(id);
    path.push(id);
    for (const dependency of byId.get(id)?.depends_on ?? []) if (byId.has(dependency)) visit(dependency);
    path.pop();
    visiting.delete(id);
    visited.add(id);
  };
  for (const node of nodes) visit(node.step_id);
  for (const nodeId of cycleNodes) issues.push({ nodeId, code: "cycle", message: "Connection creates a cycle." });
  return issues;
}

export interface GraphCreateStep extends EditableGraphNode {
  depends_on: readonly string[];
}

export function sortGraphNodes<T extends EditableGraphNode>(nodes: readonly T[]): T[] {
  return nodes
    .map((node, index) => ({ node, index }))
    .sort((left, right) => left.node.ordinal - right.node.ordinal || left.index - right.index)
    .map(({ node }) => node);
}

/** Interpret an all-omitted dependency payload as the pre-DAG ordinal chain. */
export function loadWorkflowGraph<T extends EditableGraphNode>(nodes: readonly T[]): GraphCreateStep[] {
  const ordered = sortGraphNodes(nodes);
  const graphMode = ordered.some((node) => node.depends_on !== undefined);
  if (graphMode && ordered.some((node) => node.depends_on === undefined)) {
    throw new Error("Workflow graph has mixed dependency field presence");
  }
  return ordered.map((node, index) => ({
    ...node,
    depends_on: node.depends_on === undefined
      ? index === 0 ? [] : [ordered[index - 1]!.step_id]
      : [...node.depends_on],
  }));
}

export function addDependency(
  nodes: readonly GraphCreateStep[],
  stepId: string,
  prerequisiteId: string,
): GraphCreateStep[] {
  const step = nodes.find((node) => node.step_id === stepId);
  const prerequisite = nodes.find((node) => node.step_id === prerequisiteId);
  if (!step || !prerequisite) throw new Error("Dependency references an unknown step");
  if (stepId === prerequisiteId) throw new Error("A step cannot depend on itself");
  if (step.depends_on.includes(prerequisiteId)) throw new Error("Dependency already exists");

  const dependencies = new Map(nodes.map((node) => [node.step_id, node.depends_on]));
  const reachesStep = (current: string, visited: Set<string>): boolean => {
    if (current === stepId) return true;
    if (visited.has(current)) return false;
    visited.add(current);
    return (dependencies.get(current) ?? []).some((dependency) => reachesStep(dependency, visited));
  };
  if (reachesStep(prerequisiteId, new Set())) throw new Error("Dependency would create a cycle");

  return nodes.map((node) => node.step_id === stepId
    ? { ...node, depends_on: [...node.depends_on, prerequisiteId] }
    : node);
}

export function removeDependency(
  nodes: readonly GraphCreateStep[],
  stepId: string,
  prerequisiteId: string,
): GraphCreateStep[] {
  return nodes.map((node) => node.step_id === stepId
    ? { ...node, depends_on: node.depends_on.filter((id) => id !== prerequisiteId) }
    : node);
}

export function serializeGraphSteps<T extends GraphCreateStep>(nodes: readonly T[]): T[] {
  return sortGraphNodes(nodes).map((node) => ({ ...node, depends_on: [...node.depends_on] }));
}
