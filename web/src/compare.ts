import type { Shown } from "./filters";
import type { Model } from "./model";
import type { Change, StepChange } from "./types";

/** How much of two compared scans to show. */
export type Only = "near" | "changes" | "all";
export const ONLY: [Only, string][] = [["near", "Changes and direct neighbors"], ["changes", "Changes only"], ["all", "Everything"]];

/** Each kind of change: its sign, its name, and what it means. */
export const KINDS: Record<Change, [string, string, string]> = {
  added: ["+", "added", "Only in the newer scan"],
  removed: ["−", "removed", "Only in the older scan"],
  changed: ["~", "changed", "In both scans, but not the same"],
  targets: ["→", "calls elsewhere", "Its code reads the same, but a call in it can reach something else now"],
  doc: ["¶", "comment", "Only its documentation comment changed"],
};
export const STEPS: Record<StepChange, [string, string]> = {
  added: ["+", "Added"], removed: ["−", "Removed"], changed: ["~", "Changed"],
  moved_in: ["↳", "Moved here"], moved_out: ["↰", "Moved away from here"],
};

/** Leaves out what's the same in both scans. A box says how many of its members that hides. */
export function narrow(model: Model, shown: Shown, only: Only, skip: Change[]): Shown {
  if (only === "all") return shown;
  const wanted = (change?: Change) => !!change && !skip.includes(change);
  const core = new Set(shown.boxes.filter((b) => [...model.changesIn.get(b.box.id) ?? []].some(wanted)).map((b) => b.box.id));
  const keep = new Set(core);
  if (only === "near") {
    for (const e of shown.edges) {
      if (core.has(e.from)) keep.add(e.to);
      if (core.has(e.to)) keep.add(e.from);
    }
  }
  const boxes = shown.boxes.filter((b) => keep.has(b.box.id)).map(({ box, members }) => {
    const some = members.filter((m) => wanted(m.change));
    return { box, members: some, rest: members.length - some.length };
  });
  return { ...shown, boxes, edges: shown.edges.filter((e) => keep.has(e.from) && keep.has(e.to) && (core.has(e.from) || core.has(e.to))) };
}

export interface Line { text: string; line: number; change?: "added" | "removed" }

/** Two pieces of code as one, with the lines that came and went. Old lines keep their old numbers. */
export function mergeLines(old: { line: number; lines: string[] }, now: { line: number; lines: string[] }): Line[] {
  const a = old.lines, b = now.lines, wide = b.length + 1;
  const same = new Uint16Array((a.length + 1) * wide);
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      same[i * wide + j] = a[i] === b[j] ? same[(i + 1) * wide + j + 1]! + 1 : Math.max(same[(i + 1) * wide + j]!, same[i * wide + j + 1]!);
    }
  }
  const out: Line[] = [];
  let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) { out.push({ text: b[j]!, line: now.line + j }); i++; j++; }
    else if (i < a.length && (j === b.length || same[(i + 1) * wide + j]! >= same[i * wide + j + 1]!)) { out.push({ text: a[i]!, line: old.line + i, change: "removed" }); i++; }
    else { out.push({ text: b[j]!, line: now.line + j, change: "added" }); j++; }
  }
  return out;
}
