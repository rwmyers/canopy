import {
  Background, BackgroundVariant, BaseEdge, Controls, EdgeLabelRenderer, Handle, MiniMap, NodeResizer,
  Position, ReactFlow, useInternalNode, useReactFlow, type Edge as FlowEdge, type EdgeProps, type InternalNode, type Node, type NodeProps,
} from "@xyflow/react";
import { createContext, memo, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { Side } from "./api";
import { Mark as ChangeMark } from "./Changed";
import type { Shown } from "./filters";
import { arrange, fit, SMALLEST, startSize, type Size } from "./layout";
import { signature, type Edge } from "./model";
import type { Doc } from "./history";
import type { CallStep, Change, Item, Layout } from "./types";

export type Selection = { item: string } | { edge: string } | { call: CallStep; caller: string; side?: Side } | null;
export interface Gone { id: string; title: string }
type Mark = "new" | "gone" | undefined;

interface BoxData extends Record<string, unknown> {
  shown?: Shown["boxes"][number];
  lost: string[];
  title: string;
  mark: Mark;
  change?: Change;
  fresh: Set<string>;
}
type BoxNode = Node<BoxData, "box">;
type LinkEdge = FlowEdge<{ edge: Edge; offset: number; lit: boolean }, "link">;

interface Actions {
  selected: Selection;
  select: (s: Selection) => void;
  resized: (id: string, rect: Required<Layout[string]>) => void;
  dismiss: (id: string) => void;
}
const Acts = createContext<Actions>(null!);

const SIGN = { public: "+", protected: "#", private: "−" };

function Member({ item, fresh }: { item: Item; fresh: boolean }) {
  const { selected, select } = useContext(Acts);
  const on = !!selected && "item" in selected && selected.item === item.id;
  return (
    <button className={`member${on ? " on" : ""}${item.virtual ? " virtual" : ""}${item.static ? " static" : ""}`}
      title={signature(item)} data-item={item.id} data-change={item.change} onClick={(e) => { e.stopPropagation(); select({ item: item.id }); }}>
      <i title={item.visibility}>{item.visibility ? SIGN[item.visibility] : " "}</i>
      <span>{signature(item)}</span>
      {fresh && <em className="mark new">new</em>}
      <ChangeMark change={item.change} />
    </button>
  );
}

const BoxView = memo(function BoxView({ id, data, selected }: NodeProps<BoxNode>) {
  const { select, resized, dismiss } = useContext(Acts);
  const { shown, title, mark, change, fresh, lost } = data;
  const rest = shown?.rest ?? 0;
  const fields = shown?.members.filter((m) => m.kind === "field") ?? [];
  const others = shown?.members.filter((m) => m.kind !== "field") ?? [];
  const list = (items: Item[]) => items.length > 0 && (
    <div className="members">{items.map((m) => <Member key={m.id} item={m} fresh={fresh.has(m.id)} />)}</div>
  );
  return (
    <div className={`box ${shown?.box.kind ?? "gone"}${selected ? " on" : ""}`} data-box={id} data-mark={mark} data-change={change}>
      <NodeResizer isVisible={selected} minWidth={SMALLEST.width} minHeight={SMALLEST.height}
        onResizeEnd={(_, r) => resized(id, { x: r.x, y: r.y, width: r.width, height: r.height })} />
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <Handle type="source" position={Position.Right} isConnectable={false} />
      <header onClick={() => shown?.box.item && select({ item: shown.box.item.id })}>
        <small>{shown?.box.form ?? "no longer in the code"}</small>
        <strong title={id}>{title}</strong>
        {mark && <em className={`mark ${mark}`}>{mark}</em>}
        <ChangeMark change={change} word />
        {mark === "gone" && <button className="dismiss nodrag" onClick={() => dismiss(id)}>Dismiss</button>}
      </header>
      {(fields.length > 0 || others.length > 0 || lost.length > 0 || rest > 0) && (
        <div className="scroll nowheel">
          {list(fields)}{list(others)}
          {lost.length > 0 && <div className="members">{lost.map((m) => (
            <div className="member lost" key={m} title={m} data-gone={m}><i> </i><span>{m.slice(id.length + 2)}</span><em className="mark gone">gone</em>
              <button className="dismiss nodrag" aria-label={`Dismiss ${m.slice(id.length + 2)}`} onClick={() => dismiss(m)}>×</button></div>))}</div>}
          {rest > 0 && <div className="members rest">{rest} unchanged</div>}
        </div>)}
    </div>
  );
});

/** Where the line from the middle of one box towards another point leaves the box. */
function border(node: InternalNode, to: { x: number; y: number }) {
  const w = (node.measured.width ?? 100) / 2, h = (node.measured.height ?? 50) / 2;
  const x = node.internals.positionAbsolute.x + w, y = node.internals.positionAbsolute.y + h;
  const dx = to.x - x, dy = to.y - y;
  if (!dx && !dy) return { x, y };
  const scale = 1 / Math.max(Math.abs(dx) / w, Math.abs(dy) / h);
  return { x: x + dx * scale, y: y + dy * scale };
}
const middle = (n: InternalNode) => ({
  x: n.internals.positionAbsolute.x + (n.measured.width ?? 100) / 2,
  y: n.internals.positionAbsolute.y + (n.measured.height ?? 50) / 2,
});

function LinkView({ id, source, target, data }: EdgeProps<LinkEdge>) {
  const from = useInternalNode(source), to = useInternalNode(target);
  const { selected } = useContext(Acts);
  if (!from || !to || !data) return null;
  const { edge, offset, lit } = data;
  const on = lit || (!!selected && "edge" in selected && selected.edge === id);
  let path: string, at: { x: number; y: number };
  if (source === target) {
    const right = from.internals.positionAbsolute.x + (from.measured.width ?? 0), top = from.internals.positionAbsolute.y + 24 + offset;
    path = `M ${right} ${top} C ${right + 50} ${top - 12}, ${right + 50} ${top + 42}, ${right} ${top + 30}`;
    at = { x: right + 40, y: top + 15 };
  } else {
    const a = middle(from), b = middle(to);
    const length = Math.hypot(b.x - a.x, b.y - a.y) || 1;
    // Several arrows between the same two boxes run side by side. Measured the same way for both directions.
    const turn = source < target ? 1 : -1;
    const shift = { x: (-(b.y - a.y) / length) * offset * turn, y: ((b.x - a.x) / length) * offset * turn };
    const start = border(from, b), end = border(to, a);
    const p = { x: start.x + shift.x, y: start.y + shift.y }, q = { x: end.x + shift.x, y: end.y + shift.y };
    path = `M ${p.x} ${p.y} L ${q.x} ${q.y}`;
    at = { x: (p.x + q.x) / 2, y: (p.y + q.y) / 2 };
  }
  const color = edge.change && !on ? edge.change : edge.certainty === "unknown" ? "unknown" : on ? "on" : "plain";
  const tip = edge.kind === "inherits" || edge.kind === "implements" ? "triangle" : edge.kind === "calls" ? "solid" : "open";
  const words = edge.kind === "uses" || edge.kind === "calls" ? edge.through.slice(0, 3).join(", ") + (edge.through.length > 3 ? ` +${edge.through.length - 3}` : "") : edge.kind;
  return (
    <>
      <BaseEdge id={id} path={path} markerEnd={`url(#${tip}-${color})`} interactionWidth={14}
        className={`link ${edge.kind} ${edge.certainty}${on ? " on" : ""}${edge.change ? ` ${edge.change}` : ""}`} />
      {on && words && (
        <EdgeLabelRenderer>
          <div className="link-label" style={{ transform: `translate(-50%, -50%) translate(${at.x}px, ${at.y}px)` }}>{edge.change && <><ChangeMark change={edge.change} /> </>}{words}</div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

const nodeTypes = { box: BoxView };
const edgeTypes = { link: LinkView };

function Markers() {
  const shapes = {
    triangle: <path d="M 1 1 L 13 7 L 1 13 z" className="hollow" />,
    open: <path d="M 2 2 L 12 7 L 2 12" className="line" />,
    solid: <path d="M 3 3 L 12 7 L 3 11 z" className="full" />,
  };
  return (
    <svg className="markers" aria-hidden="true"><defs>
      {(["plain", "on", "unknown", "added", "removed", "changed"] as const).flatMap((color) => Object.entries(shapes).map(([name, shape]) => (
        <marker key={name + color} id={`${name}-${color}`} className={color} viewBox="0 0 14 14" refX="13" refY="7"
          markerWidth="14" markerHeight="14" markerUnits="userSpaceOnUse" orient="auto-start-reverse">{shape}</marker>
      )))}
    </defs></svg>
  );
}

interface Props {
  shown: Shown;
  doc: Doc;
  gone: Gone[];
  lost: Map<string, string[]>;
  isNew: (id: string) => boolean;
  selected: Selection;
  select: (s: Selection) => void;
  /** A step for Undo */
  commit: (change: Partial<Doc>) => void;
  /** Automatic layout, which belongs to the step that caused it */
  amend: (change: Partial<Doc>) => void;
  dismiss: (id: string) => void;
  /** Changes when the whole diagram should be brought into view */
  focus: number;
  /** What changed in a box, if two scans are compared */
  changeOf?: (id: string) => Change | undefined;
  /** A box to bring into view */
  look?: { box: string };
}

export function ClassDiagram({ shown, doc, gone, lost, isNew, selected, select, commit, amend, dismiss, focus, changeOf, look }: Props) {
  const flow = useReactFlow();
  const [nodes, setNodes] = useState<BoxNode[]>([]);
  const sizes = useMemo(() => new Map<string, Size>(shown.boxes.map((b) => [b.box.id, startSize(b, shown.boxes.length, !!changeOf?.(b.box.id))])), [shown, changeOf]);
  const key = useMemo(() => JSON.stringify([...sizes]), [sizes]);
  const now = useRef(doc);
  now.current = doc;

  // Give every box a place. By hand-placed boxes, only the new ones move in.
  const asked = useRef(0);
  const last = useRef("");
  useEffect(() => {
    const missing = [...sizes.keys(), ...gone.map((g) => g.id)].some((id) => !now.current.layout[id]);
    if (last.current === key && !missing) return;
    last.current = key;
    if (now.current.arranged) {
      if (missing) {
        const all = new Map(sizes);
        for (const g of gone) all.set(g.id, { width: 200, height: 60 });
        amend({ layout: { ...now.current.layout, ...fit(all, now.current.layout, shown.edges) } });
      }
      return;
    }
    const ticket = ++asked.current;
    void arrange(sizes, shown.edges).then((layout) => {
      if (ticket !== asked.current || now.current.arranged) return;
      amend({ layout: { ...now.current.layout, ...layout } });
      requestAnimationFrame(() => requestAnimationFrame(() => void flow.fitView({ padding: 0.08, maxZoom: 1, duration: 200 })));
    });
  }, [key, doc.layout, doc.arranged, gone]);

  useEffect(() => {
    if (focus) requestAnimationFrame(() => requestAnimationFrame(() => void flow.fitView({ padding: 0.08, maxZoom: 1, duration: 200 })));
  }, [focus]);

  useEffect(() => {
    if (look) requestAnimationFrame(() => requestAnimationFrame(() => void flow.fitView({ nodes: [{ id: look.box }], padding: 0.6, maxZoom: 1, duration: 200 })));
  }, [look]);

  const chosenBox = selected && "item" in selected ? shown.boxes.find((b) =>
    b.box.id === selected.item || b.members.some((m) => m.id === selected.item))?.box.id : undefined;

  useEffect(() => {
    const fresh = new Set<string>();
    const made: BoxNode[] = [];
    for (const b of shown.boxes) {
      const rect = doc.layout[b.box.id];
      if (!rect) continue;
      for (const m of b.members) if (isNew(m.id)) fresh.add(m.id);
      const size = sizes.get(b.box.id)!;
      made.push({
        id: b.box.id, type: "box", position: { x: rect.x, y: rect.y }, width: rect.width ?? size.width, height: rect.height ?? size.height,
        selected: b.box.id === chosenBox, dragHandle: "header",
        data: { shown: b, lost: lost.get(b.box.id) ?? [], title: b.box.title, mark: b.box.item && isNew(b.box.id) ? "new" : undefined, change: changeOf?.(b.box.id), fresh },
      });
    }
    for (const g of gone) {
      const rect = doc.layout[g.id];
      if (rect) made.push({
        id: g.id, type: "box", position: { x: rect.x, y: rect.y }, width: rect.width ?? 200, height: rect.height ?? 60,
        dragHandle: "header", data: { lost: [], title: g.title, mark: "gone", fresh },
      });
    }
    setNodes((old) => {
      const selectedNow = new Set(old.filter((n) => n.selected).map((n) => n.id));
      return made.map((n) => ({ ...n, selected: n.selected || (!chosenBox && selectedNow.has(n.id)) }));
    });
  }, [shown, doc.layout, gone, lost, isNew, chosenBox, sizes, changeOf]);

  const edges = useMemo<LinkEdge[]>(() => {
    const pairs = new Map<string, Edge[]>();
    for (const e of shown.edges) {
      const pair = [e.from, e.to].sort().join(" ");
      (pairs.get(pair) ?? pairs.set(pair, []).get(pair)!).push(e);
    }
    return [...pairs.values()].flatMap((group) => group.map((edge, i) => ({
      id: edge.id, type: "link" as const, source: edge.from, target: edge.to,
      data: { edge, offset: (i - (group.length - 1) / 2) * 16, lit: edge.from === chosenBox || edge.to === chosenBox },
    })));
  }, [shown.edges, chosenBox]);

  const placed = useCallback((changes: Layout) =>
    commit({ layout: { ...now.current.layout, ...changes }, arranged: true }), [commit]);
  const actions = useMemo<Actions>(() => ({
    selected, select, dismiss, resized: (id, rect) => placed({ [id]: rect }),
  }), [selected, select, dismiss, placed]);

  return (
    <Acts.Provider value={actions}>
      <Markers />
      <ReactFlow<BoxNode, LinkEdge> className={chosenBox || (selected && "edge" in selected) ? "some-on" : ""}
        nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
        minZoom={0.05} maxZoom={2} nodesConnectable={false} deleteKeyCode={null} onlyRenderVisibleElements
        proOptions={{ hideAttribution: false }}
        onNodesChange={(changes) => setNodes((n) => changes.applyTo(n))}
        onNodeDragStop={(_, __, moved) => {
          const changes: Layout = {};
          for (const n of moved) {
            const old = now.current.layout[n.id];
            if (old && (old.x !== n.position.x || old.y !== n.position.y)) {
              changes[n.id] = { x: Math.round(n.position.x), y: Math.round(n.position.y), width: n.width ?? old.width, height: n.height ?? old.height };
            }
          }
          if (Object.keys(changes).length) placed(changes);
        }}
        onEdgeClick={(_, e) => select({ edge: e.id })}
        onPaneClick={() => select(null)}
      >
        <Background variant={BackgroundVariant.Dots} gap={24} size={1} />
        <Controls showInteractive={false} />
        {nodes.length > 12 && <MiniMap pannable zoomable />}
      </ReactFlow>
    </Acts.Provider>
  );
}
