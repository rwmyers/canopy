// Makes src/graph.ts from venation's schema, at the tag that rust/Cargo.toml names: npm run types
// It knows only what that schema uses, and stops at anything else.
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const here = (path) => fileURLToPath(new URL(path, import.meta.url));

export function make() {
  const [, repo, tag] = /^venation = \{ git = "file:\/\/(.+)", tag = "(.+)" \}$/m.exec(readFileSync(here("../../rust/Cargo.toml"), "utf8"));
  const schema = JSON.parse(execFileSync("git", ["-C", repo, "show", `${tag}:schema/graph.schema.json`], { encoding: "utf8" }));
  const named = Object.entries(schema.$defs).filter(([, shape]) => shape.enum || shape.oneOf || shape.type === "object");
  const names = new Map(named.map(([name]) => [name, name[0].toUpperCase() + name.slice(1)]));

  const object = ({ properties, required = [] }, more = {}) => `{ ${Object.entries({ ...more.properties, ...properties })
    .map(([key, value]) => `${key}${[...required, ...(more.required ?? [])].includes(key) ? "" : "?"}: ${type(value)}`).join("; ")} }`;

  function type(shape) {
    if (shape.$ref) {
      const name = shape.$ref.replace("#/$defs/", "");
      return names.get(name) ?? type(schema.$defs[name]);
    }
    if (shape.const !== undefined) return JSON.stringify(shape.const);
    if (shape.enum) return shape.enum.map((word) => JSON.stringify(word)).join(" | ");
    if (shape.anyOf) return shape.anyOf.map(type).join(" | ");
    if (shape.oneOf) return shape.oneOf.map((one) => `\n  | ${object(one, shape)}`).join("");
    if (shape.type === "array") return `${/^\w+$/.test(type(shape.items)) ? type(shape.items) : `(${type(shape.items)})`}[]`;
    if (shape.type === "object") return shape.properties ? object(shape) : `Record<string, ${type(shape.additionalProperties)}>`;
    const plain = { string: "string", integer: "number", boolean: "boolean", null: "null" }[shape.type];
    if (!plain) throw new Error(`types.mjs doesn't know this: ${JSON.stringify(shape)}`);
    return plain;
  }

  return [
    `// Made by tools/types.mjs from venation ${tag}. Don't change it by hand.\n`,
    ...named.map(([name, shape]) => `export type ${names.get(name)} = ${type(shape)};\n`.replace("= \n", "=\n")),
    `export type Graph = ${object(schema)};\n`,
  ].join("\n").replaceAll("{  }", "{}");
}

if (process.argv[1] === here("types.mjs")) writeFileSync(here("../src/graph.ts"), make());
