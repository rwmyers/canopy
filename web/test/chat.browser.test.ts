import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { join, resolve } from "node:path";
import { beforeAll, expect, inject, test } from "vitest";
import { Session } from "./browser";

const target = () => join(inject("work"), "canopy-sample-firmware-v1");
const root = resolve(import.meta.dirname, "../..");
let env: Record<string, string>;
const cli = (...args: string[]) => execFileSync(inject("canopy"), ["cli", ...args], { env: { ...process.env, ...env } });
beforeAll(() => { env = { XDG_CONFIG_HOME: mkdtempSync(join(inject("work"), "config-")) }; });

test("a filter from the chat applies at once, says so, and undoes", async () => {
  cli("--set", `${join(root, ".venv/bin/python")} ${join(root, "tests/stand_in_cli.py")} --mcp-config {mcp_config}`);
  const s = await Session.open(target(), [], env);
  const say = async (text: string) => { await s.page.getByRole("textbox", { name: "Message" }).fill(text); await s.page.keyboard.press("Enter"); };
  const entries = () => s.page.locator(".entries > :not(.waiting)").allInnerTexts();
  try {
    await s.button("src").click(); await s.settled();
    const before = { boxes: await s.boxes(), tags: await s.tags() };
    await say("show only what touches the heater");
    await expect.poll(entries).toEqual(["show only what touches the heater", "Showing cpp:app::Heater and its direct neighbors.",
      "Diagram changed: Within 1 step of Heater, No “calls” links, No unknown links. Undo puts it back."]);
    await s.settled();
    expect(await s.boxes()).toEqual(["cpp:app::Heater", "cpp:app::RelayHeater", "cpp:app::Thermostat"]);
    await say("hide the methods");
    await expect.poll(() => s.tags()).toEqual(["Within 1 step of Heater", "Only classes and fields", "No “calls” links", "No unknown links"]);
    await s.button("Undo").click(); await s.button("Undo").click(); await s.settled();
    expect({ boxes: await s.boxes(), tags: await s.tags() }).toEqual(before);
    // From a sequence diagram it goes to the classes, and one Undo comes back
    await s.button("Sequence").click();
    await s.pick("Find a starting method", "main");
    await say("show only what touches the heater");
    await s.box("cpp:app::Heater").waitFor();
    await s.button("Undo").click();
    await s.page.locator(".sequence").waitFor();
    // Stop, and a failure that isn't hidden
    await say("wait");
    await s.button("Stop").click();
    await expect.poll(async () => (await entries()).at(-1)).toBe("Stopped.");
    await say("fail");
    await expect.poll(async () => (await entries()).at(-1)).toContain("no credit left");
    expect(s.requests.every((r) => r.startsWith(s.url))).toBe(true);
    // Chrome logs the two failed requests itself
    expect(s.errors.filter((e) => !e.includes("409"))).toEqual([]);
  } finally { await s.close(); }

  cli("--off");
  const off = await Session.open(target(), [], env);
  try {
    await off.page.getByText("The chat box is off").waitFor();
    expect(await off.page.getByRole("textbox", { name: "Message" }).count()).toBe(0);
    expect(off.errors).toEqual([]);
  } finally { await off.close(); }
});
