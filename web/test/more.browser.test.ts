import { cpSync, existsSync, readFileSync, writeFileSync } from "node:fs";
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

test("the details show an item's documentation comment, line by line and as plain text", async () => {
  const work = join(inject("work"), "documented"), file = join(work, "graph.json");
  cpSync(join(inject("work"), "canopy-sample-firmware-v1"), work, { recursive: true });
  const graph = JSON.parse(readFileSync(file, "utf8")) as Graph;
  const doc = "Keeps the room <b>warm</b>.\n\n  - @see Heater";
  graph.items.find((i) => i.id === "cpp:app::Thermostat")!.doc = doc;
  delete graph.items.find((i) => i.id === "cpp:app::Heater")!.doc;
  writeFileSync(file, JSON.stringify(graph));
  const s = await Session.open(work);
  try {
    await s.pick("Find a class, function or folder", "Thermostat");
    await s.box("cpp:app::Thermostat").getByText("Thermostat", { exact: true }).first().click();
    expect(await s.page.locator(".detail-panel .doc").innerText()).toBe(doc);
    await s.box("cpp:app::Heater").getByText("Heater", { exact: true }).first().click();
    await expect.poll(() => s.page.locator(".detail-panel h2").innerText()).toBe("Heater");
    expect(await s.page.locator(".detail-panel .doc").count()).toBe(0);
    expect(s.errors).toEqual([]);
  } finally { await s.close(); }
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
