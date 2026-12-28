// The saved views, as canopy/schemas/view.schema.json describes them, and names for parts of the graph.
import type { Certainty, Item, Link, Step, Visibility } from "./graph";

export type { Certainty, Graph, Item, Place, Step, Visibility } from "./graph";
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
