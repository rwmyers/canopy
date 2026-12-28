import { apply } from "./filters";
import type { Side } from "./api";
import { signature, twin, type Model } from "./model";
import { stepMarks, type CallStep, type Filters, type Layout, type Step, type StepChange } from "./types";

/** One sequence diagram: the calls from a starting method, in source order. */
export interface CallNode {
  type: "call"; step: CallStep; caller: string; from: string;
  /** The column it goes to. None if canopy doesn't know the target. */
  to?: string;
  inner: Node[];
  /** Why the target's own calls aren't drawn, if it has any */
  closed?: "depth" | "again" | "guessed" | "long";
  change?: StepChange;
  /** Its text before, if only that changed */
  was?: string;
  /** The same call in both scans, drawn once for where it went and once for where it goes */
  elsewhere?: boolean;
  /** Something changed further down that isn't drawn */
  below?: boolean;
  /** The scan that its line number is from */
  side: Side;
}
export interface ReturnNode { type: "return"; at: string; line: number; text?: string; change?: StepChange; was?: string }
export interface Part { label: string; nodes: Node[]; change?: StepChange; was?: string }
export interface FrameNode { type: "frame"; kind: string; at: string; line: number; label: string; parts: Part[]; change?: StepChange; was?: string }
export type Node = CallNode | ReturnNode | FrameNode;

export interface Column { id: string; title: string; form: string; item?: string }
export interface Sequence {
  start: string;
  nodes: Node[];
  columns: Column[];
  /** Every class, method and function in the diagram, hidden or not */
  matched: Set<string>;
  calls: number;
  /** Calls that are left out because they're the same in both scans */
  rest: number;
  cut: boolean;
}

/** `changes` leaves out what's the same in both of two compared scans. */
export interface Question { start: string; depth: number; filters: Filters; hidden?: string[]; changes?: boolean }

/** Which scans a part of the flow is in. Under a call that's gone, only the older one counts. */
type In = Side | "both";
const GONE: Record<Side, StepChange[]> = { old: ["added", "moved_in"], new: ["removed", "moved_out"] };
/** What a change says about all that's inside. */
const sideOf = (change: StepChange | undefined): In => !change || change === "changed" ? "both" : GONE.old.includes(change) ? "new" : "old";

const MOST_CALLS = 1000;

export function sequence(model: Model, { start, depth, filters, hidden = [], changes = false }: Question): Sequence {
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
  // The first target is the one the declared type names
  const targetOf = (to: string[]) => to.find((id) => allowed.has(id) && !hide.has(id) && !hide.has(model.boxOf(id)!));

  const call = (step: CallStep, caller: string, from: string, path: string[], side: In, more: Pick<CallNode, "change" | "was" | "elsewhere" | "side">): CallNode[] => {
    if (filters.hide_certainty?.includes(step.certainty)) return [];
    if (!step.to.length) { calls++; return [{ type: "call", step, caller, from, inner: [], ...more }]; }
    const target = targetOf(step.to);
    if (!target) return [];
    calls++;
    const node: CallNode = { type: "call", step, caller, from, to: column(target), inner: [], ...more };
    const body = model.graph.bodies[target];
    if (step.certainty !== "certain") node.closed = "guessed";
    else if (!body) return [node];
    else if (path.includes(target)) node.closed = "again";
    else if (path.length >= depth) node.closed = "depth";
    else if (calls >= MOST_CALLS) { node.closed = "long"; cut = true; }
    else node.inner = walk(body, target, node.to!, [...path, target], side, side !== "both");
    if (side === "both" && (node.closed === "depth" || node.closed === "long") && model.compares) node.below = model.stirred.has(target);
    return [node];
  };

  /** `entered` is true in another method, under a call that came or went. What moved inside it isn't news there. */
  const walk = (steps: Step[], caller: string, at: string, path: string[], side: In, entered = false): Node[] => steps.flatMap((step): Node[] => {
    const marks = stepMarks(step);
    if (side !== "both" && marks.change && GONE[side].includes(marks.change)) return [];
    // Inside something that came or went, everything did, unless it only moved in or out of it
    const own = side === "both" || (!entered && marks.change?.startsWith("moved"));
    const change = own ? marks.change : side === "old" ? "removed" : "added";
    const inside = side === "both" ? sideOf(change) : side;
    const was = marks.change === "changed" ? marks.was! : undefined;
    const before = was && { ...step, ...Object.fromEntries(Object.entries(was).filter(([, v]) => v !== null)) } as Step;
    const s = side === "old" && before ? before : step;
    const said = side === "both" ? was?.text ?? was?.condition ?? was?.on : undefined;
    const inner = (body: Step[]) => walk(body, caller, at, path, inside, entered);
    const frame = (kind: string, label: string, parts: Part[]): Node[] =>
      parts.some((p) => p.nodes.length) ? [{ type: "frame", kind, at, line: s.line, label, parts, change, was: said }] : [];
    const branches = (list: { label: string; body: Step[] }[]) => list.flatMap((one): Part[] => {
      const { change, was } = stepMarks(one);
      if (inside !== "both") return change && GONE[inside].includes(change) ? [] : [{ label: inside === "old" ? was?.label ?? one.label : one.label, nodes: inner(one.body) }];
      return [{ label: one.label, nodes: inner(one.body), change, was: was?.label }];
    });
    switch (s.step) {
      case "call": {
        const line: Side = marks.change === "removed" || marks.change === "moved_out" || s === before ? "old" : "new";
        const old = side === "both" && was?.to && before as CallStep;
        if (old && targetOf(old.to) !== targetOf(s.to)) {
          return [...call(old, caller, at, path, "old", { change: "removed", elsewhere: true, side: "old" }),
            ...call(s, caller, at, path, "new", { change: "added", elsewhere: true, side: "new" })];
        }
        return call(s, caller, at, path, inside, { change, was: said, side: line });
      }
      case "return": return [{ type: "return", at, line: s.line, text: s.text, change, was: said }];
      case "if": {
        const parts: Part[] = [{ label: "", nodes: inner(s.then) }];
        if (s.else) {
          const sides = new Set(s.else.map((e) => sideOf(stepMarks(e).change)));
          const only = sides.size === 1 && !sides.has("both") ? [...sides][0] : undefined;
          if (inside === "both") parts.push({ label: "else", nodes: inner(s.else), change: only && (only === "old" ? "removed" : "added") });
          else if (!only || only === inside) parts.push({ label: "else", nodes: inner(s.else) });
        }
        return frame("if", s.condition, parts);
      }
      case "loop": case "closure": return frame(s.step, s.text, [{ label: "", nodes: inner(s.body) }]);
      case "switch": return frame("switch", s.on, branches(s.cases));
      case "try": return frame("try", "", [{ label: "", nodes: inner(s.body) }, ...branches(s.handlers)]);
    }
  });

  const none = { start, nodes: [], columns: [], matched, calls, rest: 0, cut };
  if (!model.items.has(start)) return none;
  const first = column(start);
  const all = walk(model.graph.bodies[start] ?? [], start, first, [start], "both");
  if (!changes) return { start, nodes: all, columns: [...columns.values()], matched, calls, rest: 0, cut };
  const nodes = onlyChanges(all), used = new Set([first]);
  let left = 0;
  for (const n of every(nodes)) if (n.type === "call") { left++; if (n.to) used.add(n.to); }
  return { start, nodes, columns: [...columns.values()].filter((c) => used.has(c.id)), matched, calls: left, rest: calls - left, cut };
}

/** The steps that changed, and what they're in. */
function onlyChanges(nodes: Node[]): Node[] {
  return nodes.flatMap((n): Node[] => {
    if (n.type === "return") return n.change ? [n] : [];
    if (n.type === "call") {
      const inner = onlyChanges(n.inner);
      return n.change || n.below || inner.length ? [{ ...n, inner }] : [];
    }
    const parts = n.parts.map((p) => ({ ...p, nodes: onlyChanges(p.nodes) }));
    const some = parts.filter((p, i) => p.nodes.length || p.change || (i === 0 && !p.label));
    return n.change || some.some((p) => p.nodes.length || p.change) ? [{ ...n, parts: some }] : [];
  });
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
/** Room for the sign of a change */
const sign = (n: { change?: StepChange }) => (n.change ? 28 : 0);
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
    const want = n.type === "return" ? letters(`return ${n.text ?? ""}`, 220) + 24 + sign(n)
      : n.type === "frame" ? 0
      : !n.to || n.to === n.from ? letters(message(model, n.step), 220) + 44 + sign(n)
      : Math.abs(order.get(n.to)! - at) === 1 ? letters(message(model, n.step), 260) + 30 + sign(n) : 0;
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
export interface FrameRow extends Row { type: "frame"; node: FrameNode; x: number; width: number; parts: { y: number; label: string; change?: StepChange; was?: string }[] }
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
      return [x - 14, x + letters(`return ${n.text ?? ""}`, 220) + 16 + sign(n)];
    }
    if (n.type === "call") {
      const label = message(model, n.step), from = now(n.from);
      let span: Span;
      if (!n.to || n.to === n.from) {
        const x = from + HALF + (n.to ? 30 : 26), width = letters(label, 320) + 16 + sign(n) + (n.closed === "depth" || n.closed === "again" ? 14 : 0) * (n.change ? 1 : 0), height = n.to ? 30 : 22;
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
      if (i > 0 || p.label) { parts.push({ y: y - top, label: p.label, change: p.change, was: p.was }); y += 22; }
      const drawn = all(p.nodes, n.at, level + 1);
      span = wider(span, drawn);
      span = wider(span, [span[0], span[0] + letters(p.label) + 20 + sign(p)]);
      if (!p.nodes.length) y += 4;
    });
    y += 6;
    span = [span[0] - 12, Math.max(span[1] + 12, span[0] + letters(`${n.kind} ${n.label}`) + 24 + sign(n))];
    Object.assign(row, { x: span[0], width: span[1] - span[0], height: y - top });
    y += 8;
    return span;
  };

  const start = seq.columns[0];
  if (start) [left, right] = run(start.id, () => { y += 8; return all(seq.nodes, start.id, 0); });
  for (const p of places.values()) { left = Math.min(left, p.x); right = Math.max(right, p.x + p.width); }
  return { rows, bars, height: y + 30, width: right + 40, left: Math.min(0, left - 16) };
}
