// The saved views, as canopy/schemas/view.schema.json describes them, and names for parts of the graph.
import type * as Plain from "./graph";
import type { Certainty, Link, Step, Visibility } from "./graph";

export type { Certainty, Place, Step, Visibility } from "./graph";

/** What's different about an item or link, if the graph compares two scans. Venation's DIFF.md describes these. */
export type Change = "added" | "removed" | "changed" | "targets" | "doc";
export type StepChange = "added" | "removed" | "changed" | "moved_in" | "moved_out";
export interface Marked<C, Was = Record<string, unknown>> { change?: C; what?: string[]; was?: Was }
type Before<T> = { [K in keyof T]?: T[K] | null };
export type Item = Plain.Item & Marked<Change, Before<Plain.Item>>;
export interface Suggestion { from: string; to: string; because: "members" | "body" | "name"; shared?: number; of?: number }
export type Graph = Omit<Plain.Graph, "items"> & {
  items: Item[];
  /** Only if it compares two scans */
  old?: { project: string; commit?: string };
  renames?: [string, string][];
  suggestions?: Suggestion[];
};
/** A step's marks. The generated types have none, because a graph of one scan has none. */
export const stepMarks = (step: object) => step as Marked<StepChange, Partial<Record<"text" | "condition" | "on" | "label", string>> & { to?: string[]; certainty?: Certainty; why?: Plain.Why | null; line?: number }>;

export type ItemKind = Item["kind"];
/** The arrows in the class diagram. Calls aren't links in the graph file. */
export type LinkKind = Link["kind"] | "calls";
export type CallStep = Extract<Step, { step: "call" }>;

export interface Filters {
  folders?: string[];
  namespaces?: string[];
  languages?: string[];
  name?: { text: string; pattern?: boolean };
  kinds?: ItemKind[];
  visibility?: Visibility[];
  hide_links?: LinkKind[];
  hide_certainty?: Certainty[];
  near?: { item: string; steps: number };
}

export interface Rect { x: number; y: number; width?: number; height?: number }
export type Layout = Record<string, Rect>;

export interface View {
  format: "canopy-view";
  version: 1;
  name: string;
  diagram: "class" | "sequence";
  commit?: string;
  filters: Filters;
  known: string[];
  hidden: string[];
  members?: Record<string, string[]>;
  layout: Layout;
  start?: string;
  depth?: number;
}
