export type TraceEvidence = {
  event_id: string;
  workflow_run_id: string;
  step_id: string;
  span_id: string;
  parent_span_id: string | null;
  span_sequence: number;
  recorded_at: string;
  trace_id: string;
  operation_ref: string;
  status: string;
  duration_ms: number | null;
  operation: string;
  target: string | null;
  worker_id: string;
  registration_generation: number;
  fencing_token: number;
  attempt_id: string;
  error_category: string | null;
  fault_injected: boolean;
  result_count: number | null;
  top_k: number | null;
  capture_complete: boolean;
  dropped_count: number;
};

export type TraceNode<T extends TraceEvidence = TraceEvidence> = {
  key: string;
  span: T;
  children: TraceNode<T>[];
  parentMissing: boolean;
  cycleBroken: boolean;
};

/**
 * Reconstruct the persisted parent IDs only. Missing parents become explicit
 * roots, and malformed cycles are cut so untrusted/corrupt evidence cannot
 * recurse forever or disappear from the viewer.
 */
export function buildTraceForest<T extends TraceEvidence>(
  spans: readonly T[],
): TraceNode<T>[] {
  const ordered = spans
    .map((span, index) => ({ span, index }))
    .sort(
      (left, right) =>
        left.span.span_sequence - right.span.span_sequence ||
        left.span.recorded_at.localeCompare(right.span.recorded_at) ||
        left.span.event_id.localeCompare(right.span.event_id) ||
        left.index - right.index,
    );

  const nodes = ordered.map(({ span, index }) => ({
    key: `${span.event_id}:${index}`,
    span,
    children: [] as TraceNode<T>[],
    parentMissing: false,
    cycleBroken: false,
  }));
  const bySpanId = new Map<string, TraceNode<T>>();
  for (const node of nodes) {
    if (!bySpanId.has(node.span.span_id)) bySpanId.set(node.span.span_id, node);
  }

  const parentOf = new Map<TraceNode<T>, TraceNode<T>>();
  for (const node of nodes) {
    const parentId = node.span.parent_span_id;
    if (!parentId) continue;
    const parent = bySpanId.get(parentId);
    if (!parent || parent === node) {
      node.parentMissing = true;
      continue;
    }
    parentOf.set(node, parent);
  }

  for (const node of nodes) {
    const seen = new Set<TraceNode<T>>([node]);
    let cursor = parentOf.get(node);
    while (cursor) {
      if (seen.has(cursor)) {
        parentOf.delete(node);
        node.cycleBroken = true;
        break;
      }
      seen.add(cursor);
      cursor = parentOf.get(cursor);
    }
  }

  for (const [node, parent] of parentOf) parent.children.push(node);
  for (const node of nodes) {
    node.children.sort(
      (left, right) =>
        left.span.span_sequence - right.span.span_sequence ||
        left.span.recorded_at.localeCompare(right.span.recorded_at) ||
        left.span.event_id.localeCompare(right.span.event_id),
    );
  }

  return nodes.filter((node) => !parentOf.has(node));
}

export function flattenTrace<T extends TraceEvidence>(
  roots: readonly TraceNode<T>[],
): TraceNode<T>[] {
  const flattened: TraceNode<T>[] = [];
  const stack = [...roots].reverse();
  while (stack.length > 0) {
    const node = stack.pop();
    if (!node) continue;
    flattened.push(node);
    for (let index = node.children.length - 1; index >= 0; index -= 1) {
      const child = node.children[index];
      if (child) stack.push(child);
    }
  }
  return flattened;
}
