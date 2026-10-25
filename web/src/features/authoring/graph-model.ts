export interface EditableGraphNode {
  step_id: string;
  name: string;
  ordinal: number;
  /** Missing means a legacy ordinal chain; [] is an explicit root. */
  depends_on?: readonly string[];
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
