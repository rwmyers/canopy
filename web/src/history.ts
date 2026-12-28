import type { Only } from "./compare";
import type { Change, Filters, Layout, View } from "./types";

/** Everything Undo covers. */
export interface Doc {
  diagram: View["diagram"];
  filters: Filters;
  hidden: string[];
  layout: Layout;
  /** True once a box was moved or resized by hand, or a view was opened. New boxes then fit around the others. */
  arranged: boolean;
  /** The items a saved view remembered. Null if no view is open. */
  known: string[] | null;
  members: Record<string, string[]>;
  /** The open view, as saved */
  view: View | null;
  /** Sequence diagram */
  start?: string;
  depth: number;
  /** How much of a comparison to show, and which kinds of change not to */
  only: Only;
  skip: Change[];
  /** The other kind of diagram, as it was left */
  other?: Omit<Doc, "other">;
}

export interface History { past: Doc[]; now: Doc; future: Doc[] }

export type Action =
  | { type: "set"; change: Partial<Doc> }        // one step for Undo
  | { type: "amend"; change: Partial<Doc> }      // belongs to the last step, such as its automatic layout
  | { type: "open"; doc: Doc }                   // a saved view, or a fresh start
  | { type: "saved"; change: Pick<Doc, "known" | "members" | "view"> }  // Undo doesn't bring old marks back
  | { type: "renamed"; ids: Map<string, string> } // old ids that now count as new ones, also for Undo
  | { type: "undo" }
  | { type: "redo" };

const MOST = 200;

export function step(state: History, change: Action): History {
  switch (change.type) {
    case "set":
      return { past: [...state.past, state.now].slice(-MOST), now: { ...state.now, ...change.change }, future: [] };
    case "amend":
      return { ...state, now: { ...state.now, ...change.change } };
    case "open":
      return { past: [...state.past, state.now].slice(-MOST), now: change.doc, future: [] };
    case "saved": {
      const mark = (doc: Doc): Doc => (doc.diagram === state.now.diagram ? { ...doc, ...change.change } : doc);
      return { past: state.past.map(mark), now: { ...mark(state.now), arranged: state.now.arranged || !!change.change.view }, future: state.future.map(mark) };
    }
    case "renamed": {
      const now = (id: string) => change.ids.get(id) ?? id;
      const move = <D extends Omit<Doc, "other">>(doc: D): D => ({
        ...doc, start: doc.start && now(doc.start), hidden: doc.hidden.map(now),
        layout: Object.fromEntries(Object.entries(doc.layout).map(([id, place]) => [now(id), place])),
        filters: doc.filters.near ? { ...doc.filters, near: { ...doc.filters.near, item: now(doc.filters.near.item) } } : doc.filters,
      });
      const all = (doc: Doc): Doc => ({ ...move(doc), other: doc.other && move(doc.other) });
      return { past: state.past.map(all), now: all(state.now), future: state.future.map(all) };
    }
    case "undo": {
      const last = state.past.at(-1);
      return last ? { past: state.past.slice(0, -1), now: last, future: [state.now, ...state.future] } : state;
    }
    case "redo": {
      const [next, ...rest] = state.future;
      return next ? { past: [...state.past, state.now], now: next, future: rest } : state;
    }
  }
}
