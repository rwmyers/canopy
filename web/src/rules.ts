import wasm from "./venation.wasm?inline";

/**
 * Venation's rules for saved views. They're proven Rust, built from ~/src/venation with
 * tools/build-wasm.sh. An id here is any string, and nothing in the rules looks inside it.
 */

const bytes = Uint8Array.from(atob(wasm.slice(wasm.indexOf(",") + 1)), (c) => c.charCodeAt(0));
const { instance } = await WebAssembly.instantiate(bytes);
const rust = instance.exports as unknown as {
  memory: WebAssembly.Memory;
  room(size: number): number;
  answer(question: number, size: number): number;
  done(answer: number, size: number): void;
};

function ask<T>(question: object): T {
  const text = new TextEncoder().encode(JSON.stringify(question));
  const at = rust.room(text.length);
  new Uint8Array(rust.memory.buffer, at, text.length).set(text);
  const answer = rust.answer(at, text.length);
  const size = new DataView(rust.memory.buffer).getUint32(answer, true);
  const said = new TextDecoder().decode(new Uint8Array(rust.memory.buffer, answer + 4, size));
  rust.done(answer, size + 4);
  const { answer: value, error } = JSON.parse(said) as { answer: T; error?: string };
  if (error) throw new Error(`venation: ${error}`);
  return value;
}

/** What's new and what's gone since a view was saved, in the order they're given here. */
export const openView = (known: string[], exist: string[], matching: string[]) =>
  ask<{ new: string[]; gone: string[] }>({ ask: "open", known, exist, matching });

/** The places to keep when a view is saved: those of what has a box now. */
export function keepPlaces<P>(places: Record<string, P>, shown: string[]): [string, P][] {
  const all = Object.entries(places);
  const { places: kept } = ask<{ places: number[] }>({ ask: "save", places: all.map(([id]) => id), shown });
  return kept.map((n) => all[n]!);
}

export interface Before<P> { known: string[]; hidden: string[]; places: Record<string, P> }

/** Moves old ids to new ones. Null if an old one still exists, or if two would end up as one. */
export function acceptRename<P>(exist: string[], moves: [string, string][], { known, hidden, places }: Before<P>): Before<P> | null {
  const all = Object.entries(places);
  const after = ask<{ known: string[]; hidden: string[]; places: [string, number][] } | null>(
    { ask: "rename", exist, moves, known, hidden, places: all.map(([id]) => id) });
  return after && { ...after, places: Object.fromEntries(after.places.map(([id, n]) => [id, all[n]![1]])) };
}

/** A gone class and a new one, with how many members each has and how many they share. */
export interface Pair { old: string; new: string; shared: number; before: number; after: number; same_title: boolean }

/** The renames to suggest, best first. */
export function suggestRenames<P extends Pair>(pairs: P[]): P[] {
  const asked = pairs.map(({ old, new: to, shared, before, after, same_title }) => ({ old, new: to, shared, before, after, same_title }));
  return ask<{ pairs: number[] }>({ ask: "suggest", pairs: asked }).pairs.map((n) => pairs[n]!);
}
