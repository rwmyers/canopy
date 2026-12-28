import { languageOf } from "./model";
import type { Why } from "./graph";

const VIRTUAL: Record<string, string> = {
  cpp: "virtual method, a subclass may run instead",
  rust: "trait method, any type with this trait may run",
  python: "another class may run instead",
};

/** The reason for a guess in words. `id` is the class or function it starts at, for its language. */
export function inWords(why: Why | undefined, id: string): string | undefined {
  switch (why) {
    case undefined: return undefined;
    case "virtual": return VIRTUAL[languageOf(id)] ?? "another method may run instead";
    case "several": return "several matches";
    case "ending": return "matched by the end of its name only";
    case "generic": return "generic type, any type that fits may be used";
  }
}
