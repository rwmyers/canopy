import type { Graph, Place, View } from "./types";

async function ask<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("canopy isn't answering. Is `canopy open` still running?");
  }
  const body = await response.json();
  if (!response.ok) throw new Error(body.error ?? response.statusText);
  return body;
}

const send = (method: string, value: unknown): RequestInit =>
  ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(value) });

export type SourcePlace = Place & { lines: string[]; cut?: number; changed?: boolean; missing?: boolean };
export type Saved = { file: string; view?: View; error?: string };

export const api = {
  graph: () => ask<{ reads: number; folder: string; graph: Graph }>("/api/graph"),
  source: (id: string) => ask<{ places: SourcePlace[] }>(`/api/source?id=${encodeURIComponent(id)}`),
  views: () => ask<{ views: Saved[] }>("/api/views"),
  saveView: (view: View) => ask<{ views: Saved[] }>("/api/views", send("PUT", view)),
  deleteView: (name: string) => ask<{ views: Saved[] }>(`/api/views?name=${encodeURIComponent(name)}`, { method: "DELETE" }),
};
