// The JSON files, as described in canopy/schemas.

export type Certainty = "certain" | "guessed" | "unknown";
export type Visibility = "public" | "protected" | "private";
export type ItemKind = "class" | "function" | "field" | "method";
export type LinkKind = "inherits" | "implements" | "uses" | "calls";

export interface Place { file: string; line: number; end?: number; role: "declaration" | "definition" }
export interface TypeRef { text: string; item?: string }

export interface Item {
  id: string;
  kind: ItemKind;
  name: string;
  at: Place[];
  owner?: string;
  namespace?: string;
  visibility?: Visibility;
  form?: string;
  type?: TypeRef;
  virtual?: boolean;
  abstract?: boolean;
  static?: boolean;
  params?: { name?: string; type: TypeRef }[];
  returns?: TypeRef;
}

export interface Link {
  kind: Exclude<LinkKind, "calls">;
  from: string;
  to: string | null;
  via?: string;
  text?: string;
  certainty: Certainty;
  why?: string;
}

export interface CallStep { step: "call"; line: number; text: string; to: string[]; certainty: Certainty; why?: string }
export interface Branch { label: string; body: Step[] }
export type Step =
  | CallStep
  | { step: "if"; line: number; condition: string; then: Step[]; else?: Step[] }
  | { step: "loop" | "closure"; line: number; text: string; body: Step[] }
  | { step: "switch"; line: number; on: string; cases: Branch[] }
  | { step: "try"; line: number; body: Step[]; handlers: Branch[] }
  | { step: "return"; line: number; text?: string };

export interface Graph {
  format: string;
  version: number;
  project: string;
  commit?: string;
  files: { path: string; language: string; parse_errors: number }[];
  items: Item[];
  links: Link[];
  bodies: Record<string, Step[]>;
}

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
