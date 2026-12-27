import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, inject, test } from "vitest";
import type { Graph } from "../src/types";
import { Session } from "./browser";

test("guessed arrows are dashed and unknown ones are gray", async () => {
  const other = await Session.open(join(inject("work"), "canopy-sample-sensor-v1"));
  try {
    await other.button("src").click(); await other.settled();
    await other.page.getByLabel("Unknown").check(); await other.settled();
    const look = (kind: string) => other.page.locator(`path.link.${kind}`).first()
      .evaluate((p) => ({ dash: getComputedStyle(p).strokeDasharray, color: getComputedStyle(p).stroke }));
    const [certain, guessed, unknown] = [await look("certain"), await look("guessed"), await look("unknown")];
    expect([certain.dash, guessed.dash, unknown.dash]).toEqual(["none", "6px, 4px", "none"]);
    expect(unknown.color).not.toBe(certain.color);
    expect(other.errors).toEqual([]);
  } finally { await other.close(); }
});

const big = join(inject("work"), "InfiniTime");
test.skipIf(!existsSync(big))("gets from InfiniTime's full scan to SystemTask and its direct neighbours with filters alone", async () => {
  const t = await Session.open(big);
  try {
    // Worked out here from the file, apart from the UI's own code
    const graph = JSON.parse(readFileSync(join(big, "graph.json"), "utf8")) as Graph;
    const task = "cpp:Pinetime::System::SystemTask";
    const wanted = new Set([task]);
    for (const l of graph.links) {
      if (l.from === task && l.to) wanted.add(l.to);
      if (l.to === task) {
        const from = graph.items.find((i) => i.id === l.from)!;
        wanted.add(from.kind === "function" ? `functions:${from.at[0]!.file}` : l.from);
      }
    }
    await t.pick("Choose a class to look around", "SystemTask");
    expect(await t.page.locator(".count").innerText()).toBe(`${wanted.size} boxes`);
    await t.page.getByRole("button", { name: /fit view/i }).click(); await t.settled();
    expect(await t.boxes()).toEqual([...wanted].sort());
    expect(t.errors).toEqual([]);
  } finally { await t.close(); }
});
