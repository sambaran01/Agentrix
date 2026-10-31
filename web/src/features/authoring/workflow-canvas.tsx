import { memo, useCallback, useEffect, useMemo, useState, type DragEvent, type KeyboardEvent as ReactKeyboardEvent } from "react";
import {
  applyEdgeChanges,
  applyNodeChanges,
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Connection,
  type Edge,
  type Node,
  type NodeChange,
  type NodeProps,
  type OnConnect,
} from "@xyflow/react";
import { ArrowRight, CircleAlert, Copy, Plus, Trash2 } from "lucide-react";
import type { GraphPosition } from "./graph-model";
import { friendlyHandlerName } from "./node-label";
import "@xyflow/react/dist/style.css";

export interface WorkflowCanvasStep {
  step_id: string;
  name: string;
  handler_id: string;
  depends_on: readonly string[];
  position: GraphPosition;
  validationMessage?: string;
}

interface HandlerNodeData extends Record<string, unknown> {
  title: string;
  handlerId: string;
  selected: boolean;
  validationMessage?: string;
  onAddAfter: (stepId: string) => void;
  onDuplicate: (stepId: string) => void;
  onDelete: (stepId: string) => void;
}

type HandlerNode = Node<HandlerNodeData, "handler">;
type WorkflowEdge = Edge<{ sourceId: string; targetId: string }>;

const HandlerCard = memo(function HandlerCard({ id, data, selected }: NodeProps<HandlerNode>) {
  return (
    <article role="group" aria-label={`${data.title}, ${data.handlerId}`} className={`workflow-node${selected ? " is-selected" : ""}${data.validationMessage ? " is-invalid" : ""}`}>
      <Handle type="target" position={Position.Left} aria-label={`Input for ${data.title}`} />
      <div className="workflow-node__topline">
        <span className="workflow-node__icon" aria-hidden="true"><ArrowRight size={15} /></span>
        <span className="workflow-node__category">Coordinator handler</span>
        {data.validationMessage ? <CircleAlert size={15} aria-label="Configuration warning" /> : null}
      </div>
      <strong className="workflow-node__title">{data.title}</strong>
      <code className="workflow-node__handler" title={data.handlerId}>{data.handlerId}</code>
      {data.validationMessage ? <span className="workflow-node__warning">{data.validationMessage}</span> : null}
      {selected ? <div className="workflow-node__actions" aria-label={`${data.title} actions`}>
        <button type="button" className="workflow-node__action" aria-label={`Duplicate ${data.title}`} onClick={(event) => { event.stopPropagation(); data.onDuplicate(id); }}><Copy size={13} /></button>
        <button type="button" className="workflow-node__action" aria-label={`Delete ${data.title}`} onClick={(event) => { event.stopPropagation(); data.onDelete(id); }}><Trash2 size={13} /></button>
      </div> : null}
      <button type="button" className="workflow-node__insert" aria-label={`Add node after ${data.title}`} title="Add node after" onClick={(event) => { event.stopPropagation(); data.onAddAfter(id); }}><Plus size={14} /></button>
      <Handle type="source" position={Position.Right} aria-label={`Output from ${data.title}`} />
    </article>
  );
});

const nodeTypes = { handler: HandlerCard };

function edgeId(source: string, target: string): string {
  return `${source}::${target}`;
}

function buildEdges(steps: readonly WorkflowCanvasStep[]): WorkflowEdge[] {
  return steps.flatMap((step) => step.depends_on.map((source) => ({
    id: edgeId(source, step.step_id),
    source,
    target: step.step_id,
    type: "smoothstep",
    animated: false,
    markerEnd: { type: "arrowclosed" as const, color: "var(--accent)" },
    data: { sourceId: source, targetId: step.step_id },
  })));
}

function WorkflowCanvasInner({
  steps,
  selectedId,
  onSelect,
  onMove,
  onConnect,
  onReconnect,
  onDelete,
  onDuplicate,
  onAddAfter,
  onDropHandler,
  canConnect,
  onEdgesDelete,
  onCanvasReady,
}: {
  steps: readonly WorkflowCanvasStep[];
  selectedId: string | null;
  onSelect: (id: string | null) => void;
  onMove: (id: string, position: GraphPosition) => void;
  onConnect: (source: string, target: string) => void;
  onReconnect: (oldSource: string, oldTarget: string, source: string, target: string) => void;
  onDelete: (ids: string[]) => void;
  onDuplicate: (id: string) => void;
  onAddAfter: (id: string) => void;
  onDropHandler: (handlerId: string, position: GraphPosition) => void;
  canConnect: (source: string, target: string) => boolean;
  onEdgesDelete: (edges: Array<{ source: string; target: string }>) => void;
  onCanvasReady: (centerPosition: () => GraphPosition) => void;
}) {
  const flow = useReactFlow<HandlerNode, WorkflowEdge>();
  const [spaceDown, setSpaceDown] = useState(false);
  const [draggingOver, setDraggingOver] = useState(false);
  const nodes = useMemo<HandlerNode[]>(() => steps.map((step) => ({
    id: step.step_id,
    type: "handler",
    position: step.position,
    selected: step.step_id === selectedId,
    data: {
      title: step.name || friendlyHandlerName(step.handler_id),
      handlerId: step.handler_id,
      selected: step.step_id === selectedId,
      validationMessage: step.validationMessage,
      onAddAfter,
      onDuplicate,
      onDelete: (id) => onDelete([id]),
    },
  })), [steps, selectedId, onAddAfter, onDuplicate, onDelete]);
  const [flowNodes, setFlowNodes] = useState<HandlerNode[]>(nodes);
  const edges = useMemo(() => buildEdges(steps), [steps]);
  const [flowEdges, setFlowEdges] = useState<WorkflowEdge[]>(edges);

  // React Flow is controlled locally while the editor owns the serialized graph.
  // Sync parent graph edits (add/delete/import/undo) into the canvas store.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => setFlowNodes(nodes), [nodes]);
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => setFlowEdges(edges), [edges]);
  useEffect(() => {
    onCanvasReady(() => {
      const rect = document.querySelector(".workflow-canvas__surface")?.getBoundingClientRect();
      return rect ? flow.screenToFlowPosition({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }) : { x: 80, y: 80 };
    });
  }, [flow, onCanvasReady]);

  const onNodesChange = useCallback((changes: NodeChange<HandlerNode>[]) => setFlowNodes((current) => applyNodeChanges(changes, current) as HandlerNode[]), []);
  const handleConnect = useCallback<OnConnect>((connection: Connection) => {
    if (!connection.source || !connection.target || !canConnect(connection.source, connection.target)) return;
    onConnect(connection.source, connection.target);
    setFlowEdges((current) => [...current, { id: edgeId(connection.source!, connection.target!), source: connection.source!, target: connection.target!, type: "smoothstep", animated: false, markerEnd: { type: "arrowclosed", color: "var(--accent)" }, data: { sourceId: connection.source!, targetId: connection.target! } }]);
  }, [canConnect, onConnect]);
  const handleReconnect = useCallback((oldEdge: WorkflowEdge, connection: Connection) => {
    if (!connection.source || !connection.target || !canConnect(connection.source, connection.target)) return;
    onReconnect(oldEdge.source, oldEdge.target, connection.source, connection.target);
    setFlowEdges((current) => current.map((edge) => edge.id === oldEdge.id ? { ...edge, id: edgeId(connection.source!, connection.target!), source: connection.source!, target: connection.target!, data: { sourceId: connection.source!, targetId: connection.target! } } : edge));
  }, [canConnect, onReconnect]);

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDraggingOver(false);
    const handlerId = event.dataTransfer.getData("application/agentrix-handler");
    if (!handlerId) return;
    const surface = event.currentTarget.getBoundingClientRect();
    const upperLeft = flow.screenToFlowPosition({ x: surface.left, y: surface.top });
    const lowerRight = flow.screenToFlowPosition({ x: surface.right, y: surface.bottom });
    const cursor = flow.screenToFlowPosition({ x: event.clientX, y: event.clientY });
    const nodeWidth = 224;
    const nodeHeight = 112;
    const x = Math.min(Math.max(upperLeft.x, cursor.x - nodeWidth / 2), Math.max(upperLeft.x, lowerRight.x - nodeWidth));
    const y = Math.min(Math.max(upperLeft.y, cursor.y - nodeHeight / 2), Math.max(upperLeft.y, lowerRight.y - nodeHeight));
    onDropHandler(handlerId, { x, y });
  }

  function onDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    setDraggingOver(true);
  }

  function handleKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.code === "Space" && !event.repeat && !["INPUT", "TEXTAREA", "SELECT"].includes((event.target as HTMLElement).tagName)) {
      event.preventDefault();
      setSpaceDown(true);
    }
  }

  return (
    <div role="application" aria-label="Workflow canvas" className={`workflow-canvas__surface${draggingOver ? " is-drop-target" : ""}`} onDrop={onDrop} onDragOver={onDragOver} onDragLeave={() => setDraggingOver(false)} onKeyDown={handleKeyDown} onKeyUp={(event) => { if (event.code === "Space") setSpaceDown(false); }} onBlur={() => setSpaceDown(false)}>
      <ReactFlow
        nodes={flowNodes}
        edges={flowEdges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        onEdgesChange={(changes) => setFlowEdges((current) => applyEdgeChanges(changes, current) as WorkflowEdge[])}
        onNodeClick={(_, node) => onSelect(node.id)}
        onPaneClick={() => onSelect(null)}
        onNodeDragStop={(_, node) => onMove(node.id, node.position)}
        onConnect={handleConnect}
        onReconnect={handleReconnect}
        onNodesDelete={(deleted) => onDelete(deleted.map((node) => node.id))}
        onEdgesDelete={(deleted) => onEdgesDelete(deleted.map((edge) => ({ source: edge.source, target: edge.target })))}
        isValidConnection={(connection) => Boolean(connection.source && connection.target && canConnect(connection.source, connection.target))}
        nodesConnectable
        edgesReconnectable
        edgesFocusable
        nodesFocusable
        deleteKeyCode={["Backspace", "Delete"]}
        selectionKeyCode="Shift"
        selectionOnDrag
        panOnDrag={spaceDown ? [0, 1, 2] : [1, 2]}
        zoomOnScroll
        zoomOnPinch
        minZoom={0.25}
        maxZoom={2}
        snapToGrid
        snapGrid={[16, 16]}
        fitView={steps.length > 0}
        fitViewOptions={{ padding: 0.25, maxZoom: 1 }}
        proOptions={{ hideAttribution: true }}
        aria-label="Agentrix workflow canvas"
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="var(--canvas-dot)" />
        <Controls position="bottom-left" showInteractive={false} />
        <MiniMap position="bottom-right" pannable zoomable style={{ width: 148, height: 92 }} nodeColor={(node) => node.id === selectedId ? "var(--accent)" : "var(--surface-raised)"} maskColor="rgb(5 10 14 / 72%)" />
      </ReactFlow>
      {draggingOver ? <div className="workflow-canvas__drop-hint" role="status">Drop to add coordinator handler</div> : null}
    </div>
  );
}

export function WorkflowCanvas(props: React.ComponentProps<typeof WorkflowCanvasInner>) {
  return <ReactFlowProvider><WorkflowCanvasInner {...props} /></ReactFlowProvider>;
}
