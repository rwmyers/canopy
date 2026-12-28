import { stepMarks, type Certainty, type Change, type Graph, type Item, type LinkKind, type Marked, type Step } from "./types";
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
  change?: "added" | "removed" | "changed";
  /** Its certainty before, if that changed */
  was?: Certainty;
}

/** An arrow, and which of the two scans has it. */
interface Sided { edge: Edge; old: boolean; new: boolean }
const BOTH = { old: true, new: true };
const sides = (change?: string) => ({ old: change !== "added" && change !== "moved_in", new: change !== "removed" && change !== "moved_out" });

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
  /** Whether this is two scans in one */
  readonly compares: boolean;
  /** Box id -> every kind of change in it */
  readonly changesIn = new Map<string, Set<Change>>();
  private farther?: Set<string>;

  constructor(readonly graph: Graph) {
    this.compares = !!graph.old;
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
    if (this.compares) this.mark();
  }

  private mark() {
    const add = (id: string | undefined, change?: Change) => {
      if (id && change) (this.changesIn.get(id) ?? this.changesIn.set(id, new Set()).get(id)!).add(change);
    };
    for (const item of this.graph.items) add(this.boxOf(item.id), item.change);
    // Another base class is a change of the class, though the class itself reads the same in the graph
    for (const link of this.graph.links) {
      const change = (link as Marked<Change>).change;
      if (change && !link.via && !this.items.get(link.from)?.change) add(this.boxOf(link.from), "changed");
    }
  }

  /** What to say about a whole box. */
  boxChange(id: string): Change | undefined {
    const box = this.boxes.get(id), all = this.changesIn.get(id);
    if (!box || !all) return undefined;
    const whole = box.item ? box.item.change : box.members.every((m) => m.change === box.members[0]!.change) ? box.members[0]!.change : undefined;
    if (whole === "added" || whole === "removed") return whole;
    return all.has("added") || all.has("removed") || all.has("changed") ? "changed" : all.has("targets") ? "targets" : "doc";
  }

  /** Methods whose own steps changed, and all that lead to one through certain calls. */
  get stirred(): Set<string> {
    if (this.farther) return this.farther;
    const callers = new Map<string, string[]>();
    for (const [caller, body] of Object.entries(this.graph.bodies)) {
      for (const call of callsIn(body)) {
        if (call.certainty === "certain") for (const to of call.to) (callers.get(to) ?? callers.set(to, []).get(to)!).push(caller);
      }
    }
    const found = new Set(this.graph.items.filter((i) => this.graph.bodies[i.id] && (i.change === "added" || i.change === "removed" || i.what?.includes("body") || i.what?.includes("targets"))).map((i) => i.id));
    for (const id of found) for (const caller of callers.get(id) ?? []) found.add(caller);
    return (this.farther = found);
  }

  /** The box an item is drawn in. */
  boxOf(id: string): string | undefined {
    const item = this.items.get(id);
    if (!item) return this.boxes.has(id) ? id : undefined;
    if (item.kind === "class") return id;
    return item.declared_in ?? `functions:${item.at[0]!.file}`;
  }

  private connect() {
    const merged = new Map<string, Sided>();
    const add = (on: { old: boolean; new: boolean }, kind: LinkKind, from: string, to: string, certainty: Certainty, why?: string, through?: string) => {
      const id = `${kind} ${certainty} ${from} > ${to}`;
      let one = merged.get(id);
      if (!one) merged.set(id, (one = { edge: { id, kind, from, to, certainty, why, through: [] }, old: false, new: false }));
      one.old ||= on.old;
      one.new ||= on.new;
      if (through && !one.edge.through.includes(through)) one.edge.through.push(through);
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
      const through = this.items.get(link.via ?? (from === link.from ? "" : link.from))?.name;
      const { change, was } = link as Marked<Change, { certainty: Certainty; why?: typeof link.why | null }>;
      add(change === "changed" ? { old: false, new: true } : sides(change), link.kind, from, to, link.certainty, inWords(link.why, link.from), through);
      if (change === "changed") add({ old: true, new: false }, link.kind, from, to, was!.certainty, inWords(was!.why ?? undefined, link.from), through);
    }
    for (const [caller, body] of Object.entries(this.graph.bodies)) {
      const from = this.boxOf(caller);
      const reach = (on: { old: boolean; new: boolean }, targets: string[], certainty: Certainty, why?: string) => {
        for (const target of targets) {
          const to = this.boxOf(target);
          if (from && to && from !== to) add(on, "calls", from, to, certainty, why, this.items.get(target)!.name);
        }
      };
      for (const call of callsIn(body)) {
        const { change, was } = stepMarks(call);
        if (was?.to) {
          reach({ old: true, new: false }, was.to, was.certainty!, inWords(was.why ?? undefined, caller));
          reach({ old: false, new: true }, call.to, call.certainty, inWords(call.why, caller));
        } else reach(change ? sides(change) : BOTH, call.to, call.certainty, inWords(call.why, caller));
      }
    }
    // One arrow is enough if the same two boxes have a certain and a guessed link of one kind
    for (const one of merged.values()) {
      const certain = one.edge.certainty === "guessed" && merged.get(`${one.edge.kind} certain ${one.edge.from} > ${one.edge.to}`);
      if (certain) { one.old &&= !certain.old; one.new &&= !certain.new; }
    }
    const pair = ({ edge }: Sided) => `${edge.kind} ${edge.from} > ${edge.to}`;
    const left = [...merged.values()].filter((one) => one.old || one.new);
    const groups = new Map<string, Sided[]>();
    for (const one of left) (groups.get(pair(one)) ?? groups.set(pair(one), []).get(pair(one))!).push(one);
    for (const one of left) {
      const group = groups.get(pair(one))!;
      const gone = group.find((o) => !o.new), fresh = group.find((o) => !o.old);
      // One that only got more or less certain is still the same arrow
      const same = group.length === 2 && gone && fresh;
      if (same && one === gone) continue;
      if (same) Object.assign(one.edge, { change: "changed", was: gone.edge.certainty });
      else if (!one.new) one.edge.change = "removed";
      else if (!one.old) one.edge.change = "added";
      this.edges.push(one.edge);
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
