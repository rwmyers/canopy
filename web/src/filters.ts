import type { Box, Edge, Model } from "./model";
import type { Filters, Item } from "./types";

export interface Shown {
  /** `rest` is how many members a comparison leaves out because they're the same */
  boxes: { box: Box; members: Item[]; rest?: number }[];
  edges: Edge[];
  /** Every item that matches the filters, hidden or not. This is what a saved view remembers. */
  matched: Set<string>;
}

/** Where the class diagram starts: calls and links that lead out of the project are off. */
export const START: Filters = { hide_links: ["calls"], hide_certainty: ["unknown"] };

const under = (path: string, tops: string[], separator: string) =>
  tops.some((t) => path === t || path.startsWith(t + separator));

/** Tests a name against the name filter. A pattern that doesn't parse matches nothing. */
export function nameTest(name: Filters["name"]): ((item: { id: string; name: string }) => boolean) | null {
  if (!name?.text) return null;
  if (name.pattern) {
    try {
      const pattern = new RegExp(name.text, "i");
      return (i) => pattern.test(i.name) || pattern.test(i.id.slice(i.id.indexOf(":") + 1));
    } catch {
      return () => false;
    }
  }
  const text = name.text.toLowerCase();
  return (i) => i.name.toLowerCase().includes(text) ||
    // Only the full name, not the parameter types
    (text.includes("::") && i.id.toLowerCase().includes(text));
}

export function allowedEdges(model: Model, filters: Filters): Edge[] {
  return model.edges.filter((e) =>
    !filters.hide_links?.includes(e.kind) && !filters.hide_certainty?.includes(e.certainty));
}

/** Boxes within a number of steps, following arrows both ways. */
export function within(edges: Edge[], start: string, steps: number): Set<string> {
  const next = new Map<string, string[]>();
  for (const e of edges) {
    (next.get(e.from) ?? next.set(e.from, []).get(e.from)!).push(e.to);
    (next.get(e.to) ?? next.set(e.to, []).get(e.to)!).push(e.from);
  }
  const found = new Set([start]);
  let edge = [start];
  for (let i = 0; i < steps && edge.length; i++) {
    edge = edge.flatMap((id) => next.get(id) ?? []).filter((id) => !found.has(id) && found.add(id));
  }
  return found;
}

export function apply(model: Model, filters: Filters, hidden: Iterable<string> = [], keep?: Set<string>): Shown {
  const edges = allowedEdges(model, filters);
  const byName = nameTest(filters.name);
  const kinds = filters.kinds ? new Set(filters.kinds) : null;
  const near = filters.near && model.boxOf(filters.near.item);
  const close = filters.near ? (near ? within(edges, near, filters.near.steps) : new Set<string>()) : null;
  const kindAndVisibility = (item: Item) =>
    (!kinds || kinds.has(item.kind)) &&
    (!filters.visibility || !item.visibility || filters.visibility.includes(item.visibility));

  const matched = new Set<string>();
  const boxes: Shown["boxes"] = [];
  const outside: Box[] = [];
  const hide = new Set(hidden);
  for (const box of model.boxes.values()) {
    // An open view keeps showing what it was saved with, even if that no longer matches
    const kept = keep ? box.members.filter((m) => keep.has(m.id)) : [];
    const keepsBox = kept.length > 0 || !!keep?.has(box.id);
    const { fits, members } = match(box);
    if (fits) matched.add(box.id);
    for (const m of members) matched.add(m.id);
    if (box.kind === "external") { if (!close || close.has(box.id)) outside.push(box); continue; }
    if (!fits && !members.length && !keepsBox) continue;
    const all = kept.length ? box.members.filter((m) => members.includes(m) || keep!.has(m.id)) : members;
    if (!hide.has(box.id)) boxes.push({ box, members: all.filter((m) => !hide.has(m.id)) });
  }
  function match(box: Box): { fits: boolean; members: Item[] } {
    const none = { fits: false, members: [] };
    if (close && !close.has(box.id)) return none;
    if (box.kind === "external") return none;
    if (filters.folders?.length && !under(box.file!, filters.folders, "/")) return none;
    if (filters.languages?.length && !filters.languages.includes(box.language!)) return none;
    const spaces = filters.namespaces;
    const inSpace = (item: Item) => !spaces?.length || under(item.namespace ?? "", spaces, "::");
    if (box.item && !inSpace(box.item)) return none;
    // A type hidden by visibility takes its members along
    if (box.item?.visibility && filters.visibility && !filters.visibility.includes(box.item.visibility)) return none;
    const named = !!box.item && (!byName || byName(box.item));
    return {
      fits: !!box.item && named && kindAndVisibility(box.item),
      members: box.members.filter((m) => kindAndVisibility(m) && (box.item || inSpace(m)) && (named || !byName || byName(m))),
    };
  }
  const seen = new Set(boxes.map((b) => b.box.id));
  // Types from outside the project have no folder or namespace. They show if something shown links to them.
  if (!kinds || kinds.has("class")) {
    const linked = new Set(edges.filter((e) => seen.has(e.from)).map((e) => e.to));
    for (const box of outside) {
      if (linked.has(box.id) && !hide.has(box.id)) { boxes.push({ box, members: [] }); seen.add(box.id); }
    }
  }
  return { boxes, edges: edges.filter((e) => seen.has(e.from) && seen.has(e.to)), matched };
}

/** Whether the filters pick a part of the project, and not just what to show of it. */
export const hasScope = (f: Filters) =>
  !!(f.folders?.length || f.namespaces?.length || f.name?.text || f.near || f.languages?.length);

/** Leaves out filters that do nothing, so two equal sets of filters are also equal as JSON. */
export function tidy(filters: Filters): Filters {
  const out: Filters = {};
  if (filters.folders?.length) out.folders = filters.folders;
  if (filters.namespaces?.length) out.namespaces = filters.namespaces;
  if (filters.languages?.length) out.languages = filters.languages;
  if (filters.name?.text) out.name = filters.name.pattern ? { text: filters.name.text, pattern: true } : { text: filters.name.text };
  if (filters.kinds) out.kinds = filters.kinds;
  if (filters.visibility) out.visibility = filters.visibility;
  if (filters.hide_links?.length) out.hide_links = filters.hide_links;
  if (filters.hide_certainty?.length) out.hide_certainty = filters.hide_certainty;
  if (filters.near) out.near = filters.near;
  return out;
}

const list = (words: string[]) => words.length < 2 ? words.join("") : `${words.slice(0, -1).join(", ")} and ${words.at(-1)}`;

/** One removable tag per filter. */
export function tags(filters: Filters, model: Model, links = "links"): { text: string; without: Filters }[] {
  const out: { text: string; without: Filters }[] = [];
  const add = (text: string, change: Partial<Filters>) => out.push({ text, without: tidy({ ...filters, ...change }) });
  if (filters.near) {
    const { item, steps } = filters.near;
    const name = model.items.get(item)?.name ?? item;
    add(steps === 0 ? `Only ${name}` : `Within ${steps} ${steps === 1 ? "step" : "steps"} of ${name}`, { near: undefined });
  }
  for (const f of filters.folders ?? []) add(`Folder ${f}`, { folders: filters.folders!.filter((x) => x !== f) });
  for (const n of filters.namespaces ?? []) add(`Namespace ${n}`, { namespaces: filters.namespaces!.filter((x) => x !== n) });
  for (const l of filters.languages ?? []) add(`Language ${l}`, { languages: filters.languages!.filter((x) => x !== l) });
  if (filters.name?.text) add(`Name ${filters.name.pattern ? "matches" : "has"} “${filters.name.text}”`, { name: undefined });
  const plural = { class: "classes", function: "functions", field: "fields", method: "methods" };
  if (filters.kinds) add(filters.kinds.length ? `Only ${list(filters.kinds.map((k) => plural[k]))}` : "No item types", { kinds: undefined });
  if (filters.visibility) add(filters.visibility.length ? `Only ${list(filters.visibility)}` : "No visibility", { visibility: undefined });
  for (const k of filters.hide_links ?? []) add(`No “${k}” links`, { hide_links: filters.hide_links!.filter((x) => x !== k) });
  for (const c of filters.hide_certainty ?? []) add(`No ${c} ${links}`, { hide_certainty: filters.hide_certainty!.filter((x) => x !== c) });
  return out;
}
