import ELK from "elkjs/lib/elk.bundled.js";
import type { Edge } from "./model";
import { signature } from "./model";
import type { Shown } from "./filters";
import type { Layout, Rect } from "./types";

export interface Size { width: number; height: number }
type Full = Required<Rect>;

const ROW = 20, HEAD = 50, GAP = 40;
export const SMALLEST: Size = { width: 140, height: 50 };

/** The size a box starts with. Long ones get a scrollbar until they're made larger, and start shorter in a crowd. */
export function startSize({ box, members, rest }: Shown["boxes"][number], crowd: number, change = false): Size {
  const tallest = crowd <= 12 ? 330 : crowd <= 40 ? 190 : 130;
  const longest = Math.max(box.title.length * 8.4 + (change ? 70 : 0), ...members.map((m) => signature(m).length * 7 + (m.change ? 30 : 14)));
  const groups = new Set(members.map((m) => m.kind === "field")).size + (rest ? 1 : 0), rows = members.length + (rest ? 1 : 0);
  return {
    width: Math.round(Math.min(340, Math.max(170, longest + 28))),
    height: Math.min(tallest, HEAD + rows * ROW + groups * 9),
  };
}

const elk = new ELK();

/** Lays out every box from scratch. */
export async function arrange(sizes: Map<string, Size>, edges: Edge[]): Promise<Layout> {
  if (!sizes.size) return {};
  const linked = new Set(edges.filter((e) => e.from !== e.to).flatMap((e) => [e.from, e.to]));
  const result = await elk.layout({
    id: "root",
    layoutOptions: {
      "elk.algorithm": "layered", "elk.direction": "RIGHT", "elk.separateConnectedComponents": "false",
      "elk.spacing.nodeNode": String(GAP), "elk.layered.spacing.nodeNodeBetweenLayers": "110",
    },
    children: [...sizes].filter(([id]) => linked.has(id)).map(([id, s]) => ({ id, ...s })),
    edges: edges.filter((e) => e.from !== e.to).map((e) => ({ id: e.id, sources: [e.from], targets: [e.to] })),
  });
  // ELK stacks each layer in one column, however tall. Fold tall ones so the whole stays readable.
  const nodes = (result.children ?? []).map((n) => ({ id: n.id, x: n.x!, y: n.y!, width: n.width!, height: n.height! }));
  const layers: (typeof nodes)[] = [];
  for (const n of nodes.sort((a, b) => a.x - b.x || a.y - b.y)) {
    const last = layers.at(-1);
    if (last && n.x < Math.max(...last.map((m) => m.x + Math.min(m.width, 60)))) last.push(n);
    else layers.push([n]);
  }
  const area = [...sizes.values()].reduce((sum, s) => sum + (s.width + 110) * (s.height + GAP), 0);
  const tallest = Math.max(700, Math.sqrt(area / 1.5));
  const out: Layout = {};
  let x = 0, bottom = 0;
  const place = (group: { id: string; width: number; height: number }[], limit: number) => {
    const total = group.reduce((sum, n) => sum + n.height + GAP, 0);
    const columns = Math.max(1, Math.round(total / limit));
    const goal = total / columns;
    let column: typeof group = [], height = 0;
    const flush = () => {
      if (!column.length) return;
      let y = -height / 2;
      for (const n of column) { out[n.id] = { x, y: Math.round(y), width: n.width, height: n.height }; y += n.height + GAP; }
      bottom = Math.max(bottom, y);
      x += Math.max(...column.map((n) => n.width)) + 60;
      column = []; height = 0;
    };
    for (const n of group) {
      if (height && height + n.height / 2 > goal) flush();
      column.push(n); height += n.height + GAP;
    }
    flush();
    x += 60;
  };
  for (const layer of layers) place(layer.sort((a, b) => a.y - b.y), tallest);
  // Boxes with no arrows go in rows underneath
  const alone = [...sizes].filter(([id]) => !linked.has(id)).map(([id, s]) => ({ id, ...s }));
  if (alone.length) {
    const wide = Math.max(x, Math.sqrt(area * 1.5));
    let left = 0, top = layers.length ? bottom + 40 : 0, deep = 0;
    for (const n of alone.sort((a, b) => a.height - b.height || a.id.localeCompare(b.id))) {
      if (left && left + n.width > wide) { left = 0; top += deep + GAP; deep = 0; }
      out[n.id] = { x: left, y: Math.round(top), width: n.width, height: n.height };
      left += n.width + GAP; deep = Math.max(deep, n.height);
    }
  }
  return out;
}

const overlaps = (a: Full, b: Full, gap: number) =>
  a.x < b.x + b.width + gap && b.x < a.x + a.width + gap && a.y < b.y + b.height + gap && b.y < a.y + a.height + gap;

/** Finds places for new boxes without moving any other, close to what they link to. */
export function fit(sizes: Map<string, Size>, layout: Layout, edges: Edge[]): Layout {
  const placed = new Map<string, Full>();
  for (const [id, size] of sizes) if (layout[id]) placed.set(id, { ...size, ...stripped(layout[id]) } as Full);
  const out: Layout = {};
  const waiting = [...sizes.keys()].filter((id) => !layout[id]).sort();
  for (const id of waiting) {
    const size = sizes.get(id)!;
    const friend = edges.flatMap((e) => (e.from === id ? [e.to] : e.to === id ? [e.from] : [])).find((o) => placed.has(o));
    const all = [...placed.values()];
    const from = friend ? placed.get(friend)! : {
      x: Math.min(0, ...all.map((r) => r.x)), y: Math.max(0, ...all.map((r) => r.y + r.height)), width: 0, height: 0,
    };
    const spot = freeSpot(from, size, all);
    placed.set(id, spot);
    out[id] = spot;
  }
  return out;
}

const stripped = (r: Rect) => Object.fromEntries(Object.entries(r).filter(([, v]) => v !== undefined));

function freeSpot(from: Full, size: Size, others: Full[]): Full {
  for (let ring = 1; ring < 200; ring++) {
    const reach = ring * 40;
    const spots = [
      { x: from.x + from.width + reach, y: from.y },
      { x: from.x, y: from.y + from.height + reach },
      { x: from.x - size.width - reach, y: from.y },
      { x: from.x, y: from.y - size.height - reach },
      { x: from.x + from.width + reach, y: from.y + from.height + reach },
    ];
    for (const s of spots) {
      const full = { ...s, ...size };
      if (!others.some((o) => overlaps(full, o, 24))) return full;
    }
  }
  return { x: from.x, y: Math.max(...others.map((o) => o.y + o.height)) + GAP, ...size };
}
