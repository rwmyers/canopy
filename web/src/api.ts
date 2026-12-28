import type { Filters, Graph, Place, View } from "./types";

async function ask<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("canopy isn't answering. Is it still running in the terminal?");
  }
  const body = await response.json();
  if (!response.ok) throw new Error(body.error ?? response.statusText);
  return body;
}

const send = (method: string, value: unknown): RequestInit =>
  ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(value) });

export type SourcePlace = Place & { lines: string[]; cut?: number; changed?: boolean; missing?: boolean };
export type Saved = { file: string; view?: View; error?: string };

export type Side = "old" | "new";
/** Where the two scans are. There's no code for a graph file that stands alone. A repo's versions also have the
 *  name that was asked for (null is the code as it is now), the commit it stood for, and what to call it. */
export type Sides = Record<Side, { target: string; code: string | null; version?: string | null; id?: string | null; name?: string }>;
/** Two versions of a repo. Null is the code as it is now. */
export type Two = Record<Side, string | null>;
export interface Version { id: string; name: string; kind: string; date: string; note: string }
export interface Versions { branch: string | null; start: string | null; versions: Version[] }
interface Compared { graph: Graph; compare: Sides }

/** The versions that the page's address asks for. */
export const asked: Two | null = (() => {
  const query = new URLSearchParams(location.search);
  return query.has("old") || query.has("new") ? { old: query.get("old"), new: query.get("new") } : null;
})();

export interface ChatState { on: boolean; cli?: string; found?: boolean; problem?: string }
export interface Proposal { filters: Filters; keep_current: boolean }

/** The commits that the page compares. A branch can move on, but the source has to fit what's drawn. */
let shown: Two = { old: null, new: null };

export const api = {
  chat: () => ask<ChatState>("/api/chat"),
  say: (message: string, talk: string | null) => ask<{ answer: string; proposals: Proposal[]; talk: string }>("/api/chat", send("POST", { message, talk })),
  stopChat: () => ask<object>("/api/chat", { method: "DELETE" }),
  graph: () => ask<{ reads: number; folder: string; graph: Graph; compare?: Sides; repo?: boolean }>("/api/graph"),
  /** The side is only for a comparison of two scans. */
  source: (id: string, side?: Side) => ask<{ places: SourcePlace[] }>(`/api/source?id=${encodeURIComponent(id)}${side ? `&side=${side}&version=${shown[side] ?? ""}` : ""}`),
  /** The comparison again, with these renames */
  compare: (renames: [string, string][]) => ask<{ graph: Graph }>("/api/compare", send("POST", { renames })),
  versions: () => ask<Versions>("/api/versions"),
  scan: () => ask<object>("/api/scan", send("POST", {})),
  /** `scan` first reads the code again, if it's one of the two. */
  compareVersions: async (two: Two, renames: [string, string][], scan: boolean) => {
    const found = await ask<Compared>("/api/compare", send("POST", { ...two, renames, scan }));
    shown = { old: found.compare.old.id!, new: found.compare.new.id! };
    return found;
  },
  views: () => ask<{ views: Saved[] }>("/api/views"),
  saveView: (view: View) => ask<{ views: Saved[] }>("/api/views", send("PUT", view)),
  deleteView: (name: string) => ask<{ views: Saved[] }>(`/api/views?name=${encodeURIComponent(name)}`, { method: "DELETE" }),
};
