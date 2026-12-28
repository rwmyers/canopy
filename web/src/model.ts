import type { Certainty, Graph, Item, LinkKind, Step } from "./types";
import { inWords } from "./why";

/** A box in the class diagram: a class, the free functions of one file, or a type from outside the project. */
export interface Box {
  id: string;
  kind: "class" | "functions" | "external";
  title: string;
  form: string;
  item?: Item;
  members: Item[];
  file?: string;
  language?: string;
  namespace?: string;
}

export interface Edge {
  id: string;
  kind: LinkKind;
  from: string;
  to: string;
  certainty: Certainty;
  /** In words */
  why?: string;
  /** The fields or calls behind this arrow */
  through: string[];
}

export const languageOf = (id: string) => id.slice(0, id.indexOf(":"));

/** Every call step in a body, however deep. */
export function* callsIn(steps: Step[]): Generator<Extract<Step, { step: "call" }>> {
  for (const s of steps) {
    if (s.step === "call") yield s;
    else if (s.step === "if") { yield* callsIn(s.then); yield* callsIn(s.else ?? []); }
    else if (s.step === "loop" || s.step === "closure") yield* callsIn(s.body);
    else if (s.step === "switch") for (const c of s.cases) yield* callsIn(c.body);
    else if (s.step === "try") { yield* callsIn(s.body); for (const c of s.handlers) yield* callsIn(c.body); }
  }
}

export class Model {
  readonly items = new Map<string, Item>();
  readonly boxes = new Map<string, Box>();
  readonly edges: Edge[] = [];
  readonly folders: string[];
  readonly namespaces: string[];
  readonly languages: string[];

  constructor(readonly graph: Graph) {
    for (const item of graph.items) this.items.set(item.id, item);
    const folders = new Set<string>(), namespaces = new Set<string>();
    for (const item of graph.items) {
      const file = item.at[0]!.file;
      if (item.kind === "class") {
        this.boxes.set(item.id, {
          id: item.id, kind: "class", title: item.name, form: (item.form ?? "class") + twin(item.id), item, members: [],
          file, language: languageOf(item.id), namespace: item.namespace,
        });
      } else if (item.kind === "function") {
        const id = this.boxOf(item.id)!;
        if (!this.boxes.has(id)) {
          this.boxes.set(id, {
            id, kind: "functions", title: file.slice(file.lastIndexOf("/") + 1), form: "functions in",
            members: [], file, language: languageOf(item.id),
          });
        }
        this.boxes.get(id)!.members.push(item);
      } else this.boxes.get(item.declared_in!)?.members.push(item);
      if (item.namespace) for (const n of prefixes(item.namespace, "::")) namespaces.add(n);
    }
    for (const f of graph.files) for (const p of prefixes(f.path, "/").slice(0, -1)) folders.add(p);
    this.folders = [...folders].sort();
    this.namespaces = [...namespaces].sort();
    this.languages = [...new Set(graph.files.map((f) => f.language))].sort();
    this.connect();
  }

  /** The box an item is drawn in. */
  boxOf(id: string): string | undefined {
    const item = this.items.get(id);
    if (!item) return this.boxes.has(id) ? id : undefined;
    if (item.kind === "class") return id;
    return item.declared_in ?? `functions:${item.at[0]!.file}`;
  }

  private connect() {
    const merged = new Map<string, Edge>();
    const add = (kind: LinkKind, from: string, to: string, certainty: Certainty, why?: string, through?: string) => {
      const id = `${kind} ${certainty} ${from} > ${to}`;
      let edge = merged.get(id);
      if (!edge) merged.set(id, (edge = { id, kind, from, to, certainty, why, through: [] }));
      if (through && !edge.through.includes(through)) edge.through.push(through);
    };
    for (const link of this.graph.links) {
      let to = link.to;
      if (to === null) {
        const name = (link.text ?? "?").replace(/<.*/s, "");
        to = `external:${name}`;
        if (!this.boxes.has(to)) this.boxes.set(to, { id: to, kind: "external", title: name, form: "not in this project", members: [] });
      }
      // A function's own name says which one in its box this is about
      const from = this.boxOf(link.from) ?? link.from;
      add(link.kind, from, to, link.certainty, inWords(link.why, link.from), this.items.get(link.via ?? (from === link.from ? "" : link.from))?.name);
    }
    for (const [caller, body] of Object.entries(this.graph.bodies)) {
      const from = this.boxOf(caller);
      for (const call of callsIn(body)) {
        for (const target of call.to) {
          const to = this.boxOf(target);
          if (from && to && from !== to) add("calls", from, to, call.certainty, inWords(call.why, caller), this.items.get(target)!.name);
        }
      }
    }
    // One arrow is enough if the same two boxes have a certain and a guessed link of one kind
    for (const edge of merged.values()) {
      if (edge.certainty === "guessed" && merged.has(`${edge.kind} certain ${edge.from} > ${edge.to}`)) continue;
      this.edges.push(edge);
    }
  }
}

/** Two classes with the same full name are told apart by file. Says which one this is. */
export function twin(id: string): string {
  const file = / \[([^\]]+)\]$/.exec(id);
  return file ? ` in ${file[1]!.slice(file[1]!.lastIndexOf("/") + 1)}` : "";
}

function prefixes(path: string, separator: string): string[] {
  const parts = path.split(separator);
  return parts.map((_, i) => parts.slice(0, i + 1).join(separator));
}

/** A member as one line of text. */
export function signature(item: Item): string {
  if (item.kind === "field") return item.type ? `${item.name}: ${item.type.text}` : item.name;
  const params = (item.params ?? []).map((p) => p.type.text).join(", ");
  const returns = item.returns && item.returns.text !== "void" ? `: ${item.returns.text}` : "";
  return `${item.name}(${params})${returns}`;
}
