// Made by tools/types.mjs from venation v0.2.0. Don't change it by hand.

export type Visibility = "public" | "protected" | "private";

export type Certainty = "certain" | "guessed" | "unknown";

export type Why = "virtual" | "several" | "ending" | "generic";

export type File = { path: string; language: string; parse_errors: number };

export type Place = { file: string; line: number; end?: number; role: "declaration" | "definition" };

export type Type = { text: string; item?: string };

export type Param = { name?: string; type: Type };

export type Item = { id: string; kind: "class" | "field" | "method" | "function"; name: string; at: Place[]; declared_in?: string; namespace?: string; visibility?: Visibility; form?: string; type?: Type; params?: Param[]; returns?: Type; virtual?: boolean; abstract?: boolean; static?: boolean; doc?: string };

export type Link = { kind: "inherits" | "implements" | "uses"; from: string; to: string | null; text?: string; via?: string; certainty: Certainty; why?: Why };

export type Step =
  | { line: number; step: "call"; text: string; to: string[]; certainty: Certainty; why?: Why }
  | { line: number; step: "if"; condition: string; then: Step[]; else?: Step[] }
  | { line: number; step: "loop" | "closure"; text: string; body: Step[] }
  | { line: number; step: "switch"; on: string; cases: ({ label: string; body: Step[] })[] }
  | { line: number; step: "try"; body: Step[]; handlers: ({ label: string; body: Step[] })[] }
  | { line: number; step: "return"; text?: string };

export type Graph = { format: "venation"; version: 1; project: string; commit?: string; files: File[]; items: Item[]; links: Link[]; bodies: Record<string, Step[]> };
