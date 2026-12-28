import { apply, type Shown } from "./filters";
import type { Doc } from "./history";
import { languageOf, type Model } from "./model";
import { acceptRename, keepPlaces, openView, suggestRenames, type Pair } from "./rules";
import { columnPlaces, sequence } from "./sequence";
import type { Layout, View } from "./types";

/** What changed in the code since a view was saved. */
export interface Changes {
  /** Match the saved filters now, and weren't there when the view was saved */
  fresh: Set<string>;
  /** Boxes whose class or function is no longer in the graph */
  goneBoxes: { id: string; title: string }[];
  /** Class id -> its members that are no longer in the graph */
  goneMembers: Map<string, string[]>;
  /** Still in the graph, but no longer match the filters */
  strayed: string[];
  renames: Rename[];
}
export interface Rename { from: string; to: string; same: number; of: number }

export const NO_CHANGES: Changes = { fresh: new Set(), goneBoxes: [], goneMembers: new Map(), strayed: [], renames: [] };

/** The last part of a full name, without parameter types. Also works for an id that's no longer in the graph. */
export function titleOf(id: string): string {
  const full = id.slice(id.indexOf(":") + 1).replace(/ \[[^\]]*\]$/, "");
  const parts = full.split("(anonymous)").pop()!.split("(")[0]!.split("::");
  return parts.pop() || full;
}

/** A class's members, without the class's own name, so a renamed class still has the same ones. */
export const memberKeys = (owner: string, members: string[]) => {
  const own = titleOf(owner);
  return members.map((m) => m.slice(owner.length + 2).replace(new RegExp(`(^|[^\\w])${own.replace(/[^\w]/g, "\\$&")}(?!\\w)`, "g"), "$1@"));
};

/** Whether the diagram still asks for what the open view was saved with. */
const asSaved = ({ view, ...doc }: Doc) => !!view &&
  JSON.stringify([view.filters, view.start, view.depth]) === JSON.stringify([doc.filters, ...(doc.diagram === "sequence" ? [doc.start, doc.depth] : [undefined, undefined])]);

/** Everything the open view asks for, in the code as it is now. */
export function matchedBySaved(model: Model, view: View): Set<string> {
  return view.diagram === "sequence" ? sequence(model, { start: view.start!, depth: view.depth!, filters: view.filters }).matched : apply(model, view.filters).matched;
}

/** The diagram, plus what an open view remembers for as long as its filters are the saved ones. */
export function show(model: Model, doc: Doc): Shown {
  const keep = doc.known && asSaved(doc) ? new Set(doc.known) : undefined;
  return apply(model, doc.filters, doc.hidden, keep);
}

export function changes(model: Model, doc: Doc, refused: Set<string>): Changes {
  if (!doc.known || !doc.view) return NO_CHANGES;
  const matched = matchedBySaved(model, doc.view);
  const known = new Set(doc.known);
  const { new: added, gone } = openView(doc.known, [...model.items.keys()], [...matched]);
  const fresh = new Set(added);
  const goneMembers = new Map<string, string[]>(), goneBoxes: Changes["goneBoxes"] = [];
  const owners = [...new Set([...gone, ...doc.known.filter((id) => model.items.get(id)?.kind === "class")])].sort((a, b) => b.length - a.length);
  for (const id of gone) {
    const owner = owners.find((o) => o !== id && id.startsWith(`${o}::`));
    if (!owner || doc.layout[id]) goneBoxes.push({ id, title: titleOf(id) });
    else if (model.items.has(owner)) goneMembers.set(owner, [...(goneMembers.get(owner) ?? []), id]);
    // The rest are members of a class that's gone too, and its box stands for them
  }
  const strayed = doc.known.filter((id) => model.items.has(id) && !matched.has(id));
  // If what the view is built around is gone, nothing matches. Look for its new name everywhere then.
  const center = doc.view.start ?? doc.view.filters.near?.item;
  const lost = center && !model.items.has(center);
  const candidates = lost
    ? [...model.boxes.values()].filter((b) => b.kind === "class" && !known.has(b.id)).map((b) => b.id)
    : [...fresh].filter((id) => model.items.get(id)!.kind === "class");
  return { fresh, goneBoxes, goneMembers, strayed, renames: findRenames(model, doc, goneBoxes.map((g) => g.id), candidates, refused) };
}

/** Pairs a gone class with a new one if they share members. Venation picks the likely ones. */
function findRenames(model: Model, doc: Doc, gone: string[], fresh: string[], refused: Set<string>): Rename[] {
  const pairs: Pair[] = [];
  for (const from of gone) {
    const before = new Set(doc.members[from] ?? []);
    if (!before.size) continue;
    for (const to of fresh) {
      if (languageOf(from) !== languageOf(to) || refused.has(`${from} ${to}`)) continue;
      const after = new Set(memberKeys(to, model.boxes.get(to)!.members.map((m) => m.id)));
      const shared = [...before].filter((m) => after.has(m)).length;
      if (shared) pairs.push({ old: from, new: to, shared, before: before.size, after: after.size, same_title: titleOf(from) === titleOf(to) });
    }
  }
  if (!pairs.length) return [];
  return suggestRenames(pairs).map((p) => ({ from: p.old, to: p.new, same: p.shared, of: Math.max(p.before, p.after) }));
}

/** The gone ids that a rename moves: the class, its members, and the classes inside it. */
function movesFor(model: Model, doc: Doc, { from, to }: Rename): [string, string][] {
  const now = model.boxes.get(to)!.members.map((m) => m.id);
  const newIds = new Map(memberKeys(to, now).map((key, i) => [key, now[i]!]));
  const inside = [...new Set([...doc.known!, ...doc.hidden, ...Object.keys(doc.layout), ...Object.keys(doc.members), doc.start ?? from, doc.view?.start ?? from])]
    .filter((id) => id.startsWith(`${from}::`) && !model.items.has(id));
  const moves: [string, string][] = [[from, to]], used = new Set([to]), old = new Set([from, ...inside]);
  const add = (id: string, target: string) => { if (!used.has(target) && !old.has(target)) { moves.push([id, target]); used.add(target); } };
  // A member that's still in the new class first. The others keep the rest of their name.
  const same = (id: string) => newIds.get(memberKeys(from, [id])[0]!);
  for (const id of inside) { const target = same(id); if (target) add(id, target); }
  for (const id of inside) if (!same(id)) add(id, to + id.slice(from.length));
  return moves;
}

/** Treats a gone class as the same one as a new class: the new one takes over its place. */
export function carryOver(model: Model, doc: Doc, rename: Rename): Partial<Doc> {
  const moves = movesFor(model, doc, rename);
  const after = acceptRename(model.graph.items.map((i) => i.id), moves, { known: doc.known!, hidden: doc.hidden, places: doc.layout });
  if (!after) throw new Error(`${rename.from} can't become ${rename.to}`);
  const newId = new Map(moves), move = (id: string) => newId.get(id) ?? id;
  const members = Object.entries(doc.members);
  const around = <T extends { filters: View["filters"]; start?: string }>(x: T): T => ({
    ...x, ...(x.start ? { start: move(x.start) } : {}),
    ...(x.filters.near?.item === rename.from ? { filters: { ...x.filters, near: { ...x.filters.near, item: rename.to } } } : {}),
  });
  const { filters, start } = around(doc);
  return {
    layout: after.places, known: after.known, hidden: after.hidden, filters, start, view: doc.view && around(doc.view),
    // Those that move come last, so that they win
    members: Object.fromEntries([...members.filter(([id]) => !newId.has(id)), ...members.filter(([id]) => newId.has(id)).map(([id, m]) => [move(id), m] as const)]),
  };
}

/** Forgets something that's gone, and what belonged to it. */
export function forget(doc: Doc, id: string): Partial<Doc> {
  const mine = (x: string) => x === id || x.startsWith(`${id}::`);
  return {
    known: doc.known!.filter((x) => !mine(x) || (x !== id && doc.layout[x])),
    layout: Object.fromEntries(Object.entries(doc.layout).filter(([x]) => x !== id)),
    members: Object.fromEntries(Object.entries(doc.members).filter(([x]) => x !== id)),
  };
}

export function toView(name: string, model: Model, doc: Doc): View {
  // Only what matches the filters. Items kept from an earlier save leave when their view is saved again.
  let matched: Set<string>, layout: Layout;
  if (doc.diagram === "sequence") {
    const asked = { start: doc.start!, depth: doc.depth, filters: doc.filters };
    matched = sequence(model, asked).matched;
    const seq = sequence(model, { ...asked, hidden: doc.hidden });
    const places = columnPlaces(model, seq, seq.columns, doc.arranged ? doc.layout : {});
    layout = Object.fromEntries([...places].map(([id, p]) => [id, { x: p.x, y: 0, width: p.width }]));
  } else {
    const all = apply(model, doc.filters);
    matched = all.matched;
    layout = Object.fromEntries(keepPlaces(doc.layout, all.boxes.map((b) => b.box.id)));
  }
  const classes = [...matched].filter((id) => model.items.get(id)!.kind === "class").sort();
  return {
    format: "canopy-view", version: 1, name, diagram: doc.diagram,
    ...(model.graph.commit ? { commit: model.graph.commit } : {}),
    filters: doc.filters,
    known: [...matched].sort(),
    hidden: doc.hidden.filter((id) => model.items.has(id) || model.boxes.has(id)).sort(),
    members: Object.fromEntries(classes.map((id) => [id, memberKeys(id, model.boxes.get(id)!.members.map((m) => m.id)).sort()])),
    layout: Object.fromEntries(Object.entries(layout).sort(([a], [b]) => (a < b ? -1 : 1))),
    ...(doc.diagram === "sequence" ? { start: doc.start!, depth: doc.depth } : {}),
  };
}

export function fromView(view: View): Doc {
  return {
    diagram: view.diagram, view, filters: view.filters, hidden: view.hidden, layout: view.layout, arranged: true,
    known: view.known, members: view.members ?? {}, start: view.start, depth: view.depth ?? 3, only: "all", skip: [],
  };
}
