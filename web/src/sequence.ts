import { apply } from "./filters";
import { signature, twin, type Model } from "./model";
import type { CallStep, Filters, Layout, Step } from "./types";

/** One sequence diagram: the calls from a starting method, in source order. */
export interface CallNode {
  type: "call"; step: CallStep; caller: string; from: string;
  /** The column it goes to. None if canopy doesn't know the target. */
  to?: string;
  inner: Node[];
  /** Why the target's own calls aren't drawn, if it has any */
  closed?: "depth" | "again" | "guessed" | "long";
}
export interface ReturnNode { type: "return"; at: string; line: number; text?: string }
export interface FrameNode { type: "frame"; kind: string; at: string; line: number; label: string; parts: { label: string; nodes: Node[] }[] }
export type Node = CallNode | ReturnNode | FrameNode;

export interface Column { id: string; title: string; form: string; item?: string }
export interface Sequence {
  start: string;
  nodes: Node[];
  columns: Column[];
  /** Every class, method and function in the diagram, hidden or not */
  matched: Set<string>;
  calls: number;
  cut: boolean;
}

export interface Question { start: string; depth: number; filters: Filters; hidden?: string[] }

const MOST_CALLS = 1000;

export function sequence(model: Model, { start, depth, filters, hidden = [] }: Question): Sequence {
  const allowed = apply(model, { ...filters, near: undefined, hide_links: undefined }).matched;
  const hide = new Set(hidden);
  const columns = new Map<string, Column>(), matched = new Set<string>();
  let calls = 0, cut = false;

  const column = (method: string) => {
    const id = model.boxOf(method)!, box = model.boxes.get(id)!;
    if (!columns.has(id)) columns.set(id, { id, title: box.title, form: box.form, item: box.item?.id });
    matched.add(method);
    if (box.item) matched.add(box.item.id);
    return id;
  };

  const call = (step: CallStep, caller: string, from: string, path: string[]): CallNode[] => {
    if (filters.hide_certainty?.includes(step.certainty)) return [];
    if (!step.to.length) { calls++; return [{ type: "call", step, caller, from, inner: [] }]; }
    // The first target is the one the declared type names
    const target = step.to.find((id) => allowed.has(id) && !hide.has(id) && !hide.has(model.boxOf(id)!));
    if (!target) return [];
    calls++;
    const node: CallNode = { type: "call", step, caller, from, to: column(target), inner: [] };
    const body = model.graph.bodies[target];
    if (step.certainty !== "certain") node.closed = "guessed";
    else if (!body) return [node];
    else if (path.includes(target)) node.closed = "again";
    else if (path.length >= depth) node.closed = "depth";
    else if (calls >= MOST_CALLS) { node.closed = "long"; cut = true; }
    else node.inner = walk(body, target, node.to!, [...path, target]);
    return [node];
  };

  const walk = (steps: Step[], caller: string, at: string, path: string[]): Node[] => steps.flatMap((s): Node[] => {
    const inner = (body: Step[]) => walk(body, caller, at, path);
    const frame = (kind: string, label: string, parts: FrameNode["parts"]): Node[] =>
      parts.some((p) => p.nodes.length) ? [{ type: "frame", kind, at, line: s.line, label, parts }] : [];
    switch (s.step) {
      case "call": return call(s, caller, at, path);
      case "return": return [{ type: "return", at, line: s.line, text: s.text }];
      case "if": return frame("if", s.condition, [{ label: "", nodes: inner(s.then) }, ...(s.else ? [{ label: "else", nodes: inner(s.else) }] : [])]);
      case "loop": case "closure": return frame(s.step, s.text, [{ label: "", nodes: inner(s.body) }]);
      case "switch": return frame("switch", s.on, s.cases.map((c) => ({ label: c.label, nodes: inner(c.body) })));
      case "try": return frame("try", "", [{ label: "", nodes: inner(s.body) }, ...s.handlers.map((c) => ({ label: c.label, nodes: inner(c.body) }))]);
    }
  });

  const none = { start, nodes: [], columns: [], matched, calls, cut };
  if (!model.items.has(start)) return none;
  const first = column(start);
  const nodes = walk(model.graph.bodies[start] ?? [], start, first, [start]);
  return { start, nodes, columns: [...columns.values()], matched, calls, cut };
}

/** What a message says: the method and what it's called with. */
export function message(model: Model, step: CallStep): string {
  const name = step.to.length ? model.items.get(step.to[0]!)!.name : "";
  const at = name ? step.text.lastIndexOf(`${name}(`) : -1;
  return at > 0 ? step.text.slice(at) : step.text;
}

export const methodTitle = (model: Model, id: string) => {
  const item = model.items.get(id);
  if (!item) return id;
  return `${item.declared_in ? `${model.items.get(item.declared_in)!.name}${twin(item.declared_in)}::` : ""}${signature(item)}`;
};

// ---- where everything goes

export interface Place { x: number; width: number }
const letters = (text: string, most = 300) => Math.min(most, text.length * 7);
const GAP = 36, FIRST = 24;

function* every(nodes: Node[]): Generator<Node> {
  for (const n of nodes) {
    yield n;
    if (n.type === "call") yield* every(n.inner);
    else if (n.type === "frame") for (const p of n.parts) yield* every(p.nodes);
  }
}

/** A place for each column. Columns without a saved one go in order of first use, or to the right of the saved ones. */
export function columnPlaces(model: Model, seq: Pick<Sequence, "nodes">, columns: { id: string; title: string }[], layout: Layout): Map<string, Place> {
  const order = new Map(columns.map((c, i) => [c.id, i]));
  const room = columns.map(() => 0); // needed to the right of each column's middle
  for (const n of every(seq.nodes)) {
    const at = order.get(n.type === "call" ? n.from : n.at)!;
    const want = n.type === "return" ? letters(`return ${n.text ?? ""}`, 220) + 24
      : n.type === "frame" ? 0
      : !n.to || n.to === n.from ? letters(message(model, n.step), 220) + 44
      : Math.abs(order.get(n.to)! - at) === 1 ? letters(message(model, n.step), 260) + 30 : 0;
    const left = n.type === "call" && n.to ? Math.min(at, order.get(n.to)!) : at;
    room[left] = Math.max(room[left]!, want);
  }
  const places = new Map<string, Place>();
  let x = FIRST, middle = -Infinity, before = 0;
  const saved = columns.some((c) => layout[c.id]);
  if (saved) x = Math.max(...Object.values(layout).map((r) => r.x + (r.width ?? 140))) + GAP;
  columns.forEach((c, i) => {
    const width = Math.max(110, Math.min(260, c.title.length * 8.5 + 30)), kept = layout[c.id];
    if (kept) { places.set(c.id, { x: kept.x, width: kept.width ?? width }); return; }
    x = Math.round(Math.max(x, middle + before - width / 2));
    places.set(c.id, { x, width: Math.round(width) });
    middle = x + width / 2; before = room[i]!;
    x += width + GAP;
  });
  return places;
}

export interface Row { y: number; height: number; level: number }
export interface CallRow extends Row { type: "call"; node: CallNode; from: number; to?: number; label: string; x: number; width: number }
export interface ReturnRow extends Row { type: "return"; node: ReturnNode; x: number }
export interface FrameRow extends Row { type: "frame"; node: FrameNode; x: number; width: number; parts: { y: number; label: string }[] }
export interface Bar { x: number; y: number; height: number }
export interface Drawing { rows: (CallRow | ReturnRow | FrameRow)[]; bars: Bar[]; height: number; width: number; left: number }

const HALF = 5;

/** Puts every step below the one before it. Source order, top to bottom. */
export function draw(model: Model, seq: Sequence, places: Map<string, Place>): Drawing {
  const rows: Drawing["rows"] = [], bars: Bar[] = [], active = new Map<string, number>();
  let y = 14, left = 0, right = 0;
  const middle = (id: string) => { const p = places.get(id)!; return p.x + p.width / 2; };
  const now = (id: string) => middle(id) + Math.max(0, (active.get(id) ?? 0) - 1) * HALF;
  type Span = [number, number];
  const wider = (a: Span, b: Span): Span => [Math.min(a[0], b[0]), Math.max(a[1], b[1])];

  const run = (id: string, body: () => Span): Span => {
    active.set(id, (active.get(id) ?? 0) + 1);
    const bar: Bar = { x: now(id) - HALF, y, height: 0 };
    bars.push(bar);
    const span = body();
    y += 4;
    bar.height = Math.max(14, y - bar.y);
    active.set(id, active.get(id)! - 1);
    return span;
  };

  const all = (nodes: Node[], at: string, level: number) => nodes.reduce<Span>((s, n) => wider(s, one(n, level)), [now(at) - HALF, now(at) + HALF]);

  const one = (n: Node, level: number): Span => {
    if (n.type === "return") {
      const x = now(n.at) + HALF + 5;
      rows.push({ type: "return", node: n, level, y, height: 20, x });
      y += 22;
      return [x - 14, x + letters(`return ${n.text ?? ""}`, 220) + 16];
    }
    if (n.type === "call") {
      const label = message(model, n.step), from = now(n.from);
      let span: Span;
      if (!n.to || n.to === n.from) {
        const x = from + HALF + (n.to ? 30 : 26), width = letters(label, 320) + 16, height = n.to ? 30 : 22;
        rows.push({ type: "call", node: n, level, y, height, from: from + HALF, to: n.to ? from + HALF : undefined, label, x, width });
        y += height;
        span = [from - HALF, x + width];
      } else {
        const to = now(n.to), forward = middle(n.to) > middle(n.from);
        const a = from + (forward ? HALF : -HALF), b = (active.get(n.to) ? to + HALF : to) + (forward ? -HALF : HALF);
        rows.push({ type: "call", node: n, level, y, height: 32, from: a, to: b, label, x: Math.min(a, b) + 6, width: Math.abs(b - a) - 12 });
        y += 32;
        span = [Math.min(a, b), Math.max(a, b)];
      }
      if (n.to && n.inner.length) { y -= 6; span = wider(span, run(n.to, () => { y += 8; return all(n.inner, n.to!, level + 1); })); y += 4; }
      return span;
    }
    y += 6;
    const top = y, parts: FrameRow["parts"] = [];
    const row: FrameRow = { type: "frame", node: n, level, y: top, height: 0, x: 0, width: 0, parts };
    rows.push(row);
    let span: Span = [now(n.at) - HALF, now(n.at) + 90];
    n.parts.forEach((p, i) => {
      // The first part shares the frame's own line, unless it has a label too, as in a switch
      if (i === 0) y += 26;
      if (i > 0 || p.label) { parts.push({ y: y - top, label: p.label }); y += 22; }
      const drawn = all(p.nodes, n.at, level + 1);
      span = wider(span, drawn);
      span = wider(span, [span[0], span[0] + letters(p.label) + 20]);
      if (!p.nodes.length) y += 4;
    });
    y += 6;
    span = [span[0] - 12, Math.max(span[1] + 12, span[0] + letters(`${n.kind} ${n.label}`) + 24)];
    Object.assign(row, { x: span[0], width: span[1] - span[0], height: y - top });
    y += 8;
    return span;
  };

  const start = seq.columns[0];
  if (start) [left, right] = run(start.id, () => { y += 8; return all(seq.nodes, start.id, 0); });
  for (const p of places.values()) { left = Math.min(left, p.x); right = Math.max(right, p.x + p.width); }
  return { rows, bars, height: y + 30, width: right + 40, left: Math.min(0, left - 16) };
}
