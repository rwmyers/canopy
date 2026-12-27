import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, inject, test } from "vitest";
import type { View } from "../src/types";
import { Session } from "./browser";

const target = (name: string) => join(inject("work"), name);
const pick = "Find a starting method";
const steps = (s: Session) => s.page.locator(".steps");
const calls = (s: Session) => s.page.locator(".call").evaluateAll((all) => all.map((c) => (c as HTMLElement).innerText.trim()));
const columns = (s: Session) => s.page.locator(".column").evaluateAll((all) => Object.fromEntries(all.map((c) => {
  const e = c as HTMLElement; return [e.dataset.column!, { x: e.offsetLeft, width: e.offsetWidth, mark: e.dataset.mark ?? "" }];
})));

/** What's on screen, written the way the answer files write it. */
const onScreen = (s: Session) => steps(s).evaluate((root) => {
  const rows = [...root.querySelectorAll<HTMLElement>("[data-step], .frame-part")].map((e) => {
    const frame = e.parentElement!.classList.contains("frame") ? e.parentElement! : null;
    return { e, y: (frame ? frame.offsetTop : 0) + e.offsetTop, level: +e.dataset.level! };
  }).sort((a, b) => a.y - b.y);
  const out: string[] = [], open: { level: number; kind: string; pad: number; inner: number }[] = [];
  for (const { e, level } of rows) {
    const part = e.classList.contains("frame-part");
    while (open.length && (part ? open.at(-1)!.level > level : open.at(-1)!.level >= level)) open.pop();
    const inside = open.at(-1), pad = "  ".repeat(inside && !part ? inside.inner : inside ? inside.pad : 1);
    const text = (e.querySelector("span")?.textContent ?? "").trim(), line = e.dataset.line;
    if (part) {
      const word = { if: "", switch: "case ", try: "handler " }[inside!.kind];
      out.push(`${pad}  ${word}${text}`);
      inside!.inner = inside!.pad + 2;
    } else if (e.dataset.step === "call") {
      const to = JSON.parse(e.dataset.to!) as string[], why = /Guessed: (.*)/.exec(e.title);
      out.push(`${pad}${line} call ${text} => ${e.dataset.certainty}${to.length ? ` ${to.join(" | ")}` : ""}${why ? ` (${why[1]})` : ""}`);
    } else {
      out.push(`${pad}${line} ${e.dataset.step}${text ? ` ${text}` : ""}`);
      if (e.dataset.step === "return") continue;
      const at = pad.length / 2;
      if (e.dataset.step === "if") out.push(`${pad}  then`);
      open.push({ level, kind: e.dataset.step!, pad: at, inner: at + (e.dataset.step === "if" ? 2 : 1) });
    }
  }
  return out;
});

/** The arrow says only the message. The answer file also has what it's called on. */
const short = (row: string) => {
  const m = /^(\s*\d+ call )(.*)( => (?:certain|guessed) (?:\S*?::)?([\w~]+)\(.*)$/.exec(row);
  if (!m) return row;
  const at = m[2]!.lastIndexOf(`${m[4]}(`);
  return at > 0 ? m[1] + m[2]!.slice(at) + m[3] : row;
};

describe.each(["canopy-sample-firmware", "canopy-sample-sensor", "canopy-sample-notes"])("%s", (name) => {
  test("every method's diagram matches the answer file", async () => {
    const answers = readFileSync(join(target(`v1/${name}`), "canopy-answer.txt"), "utf8").split("\n").map((r) => r.trimEnd());
    const bodies = new Map<string, string[]>();
    let into: string[] | null = null;
    for (const row of answers) {
      if (row.startsWith("body ")) bodies.set(row.slice(5), (into = []));
      else if (row.startsWith("  ")) into?.push(row);
      else into = null;
    }
    expect(bodies.size).toBeGreaterThan(9);
    const s = await Session.open(target(`${name}-v1`));
    try {
      await s.button("Sequence").click();
      await s.page.getByLabel("Calls deep").fill("1");
      for (const [id, rows] of bodies) {
        await s.page.getByRole("combobox", { name: pick, exact: true }).fill(id);
        await s.page.getByRole("option").first().click();
        await s.page.locator(`.chosen[title=${JSON.stringify(id)}]`).waitFor();
        expect([id, ...await onScreen(s)]).toEqual([id, ...rows.map(short)]);
      }
      expect(s.errors).toEqual([]);
    } finally { await s.close(); }
  });
});

test("depth, clicking a guessed call, filters, moving and undo", async () => {
  const s = await Session.open(target("canopy-sample-firmware-v1"));
  const tick = "cpp:app::Thermostat::tick(int)", heater = "cpp:app::Heater";
  try {
    await s.button("Sequence").click();
    await s.pick(pick, "main");
    const count = async () => (await calls(s)).length;
    await s.page.getByLabel("Calls deep").fill("1");
    await expect.poll(() => calls(s)).toEqual(expect.arrayContaining(["run(6) ⋯", "run() ⋯"].map((t) => expect.stringContaining(t.slice(0, 5)))));
    const one = await count();
    await s.page.getByLabel("Calls deep").fill("4");
    await expect.poll(count).toBeGreaterThan(one + 10);
    // Lines run down the page in source order, and a call is on its caller's side of the target's calls
    const order = await calls(s);
    expect(order.findIndex((c) => c.startsWith("handle("))).toBeLessThan(order.findIndex((c) => c.startsWith("tick(")));

    const guessed = s.page.locator(".call.guessed", { hasText: "on()" });
    await guessed.click();
    const targets = () => s.page.locator(".targets [data-target]").evaluateAll((all) => all.map((t) => (t as HTMLElement).dataset.target));
    await expect.poll(targets).toEqual(["cpp:app::Heater::on()", "cpp:app::RelayHeater::on()"]);
    await expect.poll(() => s.page.locator(".excerpt .here").innerText()).toContain("heater.on()");
    const look = (kind: string) => s.page.locator(`.sequence path.link.${kind}:not(.on)`).first().evaluate((p) => ({ dash: getComputedStyle(p).strokeDasharray, color: getComputedStyle(p).stroke }));
    const [certain, dashed, unknown] = [await look("certain"), await look("guessed"), await look("unknown")];
    expect([certain.dash, dashed.dash, unknown.dash]).toEqual(["none", "6px, 4px", "none"]);
    expect(unknown.color).not.toBe(certain.color);

    await s.page.getByLabel("Unknown").uncheck();
    await expect.poll(() => s.page.locator(".call.unknown").count()).toBe(0);
    expect(await s.tags()).toEqual(["No unknown calls"]);
    await s.button("Undo").click();
    await expect.poll(() => s.page.locator(".call.unknown").count()).toBeGreaterThan(5);

    // Start from a method in the middle, then move, resize and hide its columns
    await s.pick(pick, tick);
    expect(Object.keys(await columns(s))).toEqual(["cpp:app::Thermostat", heater]);
    const before = await columns(s), head = (await s.page.locator(`.column[data-column="${heater}"]`).boundingBox())!;
    await s.drag({ x: head.x + 40, y: head.y + 20 }, 130, 0);
    expect((await columns(s))[heater]).toEqual({ ...before[heater]!, x: before[heater]!.x + 130 });
    await s.drag({ x: head.x + 130 + head.width, y: head.y + 20 }, 60, 0);
    expect((await columns(s))[heater]).toEqual({ ...before[heater]!, x: before[heater]!.x + 130, width: before[heater]!.width + 60 });
    await s.button("Undo").click(); await s.button("Undo").click();
    expect(await columns(s)).toEqual(before);
    await s.page.locator(`.column[data-column="${heater}"] .name`).click();
    await s.button("Hide").click();
    // The guessed call still has another possible target
    await expect.poll(async () => Object.keys(await columns(s))).toEqual(["cpp:app::Thermostat", "cpp:app::RelayHeater"]);
    await s.page.locator('.column[data-column="cpp:app::RelayHeater"] .name').click();
    await s.button("Hide").click();
    await expect.poll(async () => Object.keys(await columns(s))).toEqual(["cpp:app::Thermostat"]);
    await s.button("Undo").click(); await s.button("Undo").click();
    await expect.poll(() => columns(s)).toEqual(before);

    // Each kind of diagram is left as it was
    await s.button("Classes").click();
    await s.page.getByText("What do you want to look at?").waitFor();
    await s.button("Sequence").click();
    await expect.poll(() => columns(s)).toEqual(before);
    expect(s.requests.every((r) => r.startsWith(s.url))).toBe(true);
    expect(s.errors).toEqual([]);
  } finally { await s.close(); }
});

test("a sequence view saved on v1 opens on v2", async () => {
  const work = mkdtempSync(join(inject("work"), "seq-")), code = join(work, "canopy-sample-firmware"), out = join(work, "target");
  const quiet = ["-c", "advice.detachedHead=false"];
  execFileSync("git", ["clone", "-q", ...quiet, "--branch", "v1", resolve(import.meta.dirname, "../../../canopy-sample-firmware"), code]);
  execFileSync(inject("canopy"), ["scan", code, "--out", out]);
  const s = await Session.open(out);
  try {
    await s.button("Sequence").click();
    await s.pick(pick, "main");
    await s.page.getByLabel("Calls deep").fill("4");
    await expect.poll(async () => (await calls(s)).length).toBeGreaterThan(15);
    const box = (await s.page.locator('.column[data-column="cpp:app::MessageQueue"]').boundingBox())!;
    await s.drag({ x: box.x + 30, y: box.y + 20 }, 45, 0);
    const before = await columns(s);
    await s.button("Views").click();
    await s.page.getByLabel("Name of the view").fill("Start-up");
    await s.button("Save").click();
    await s.button("View: Start-up").waitFor();
    const view = JSON.parse(readFileSync(join(out, "views/start-up.json"), "utf8")) as View;
    expect([view.diagram, view.start, view.depth]).toEqual(["sequence", "cpp:main()", 4]);

    execFileSync("git", ["-C", code, ...quiet, "checkout", "-q", "v2"]);
    execFileSync(inject("canopy"), ["scan", "--out", out]);
    await s.reset();
    await s.button("Views").click(); await s.button("Start-up").click();
    await s.page.locator(".column").first().waitFor();
    const now = await columns(s);
    // Worked out by hand: main() now beeps, which sets a pin, and makes another heater. Logging is gone
    expect(Object.entries(now).filter(([, c]) => c.mark === "new").map(([id]) => id).sort()).toEqual(["cpp:app::Buzzer", "cpp:app::SolidStateHeater", "cpp:drivers::Pin"]);
    expect(Object.entries(now).filter(([, c]) => c.mark === "gone").map(([id]) => id).sort()).toEqual(["cpp:app::Logger", "cpp:app::RelayHeater"]);
    for (const [id, c] of Object.entries(before)) expect([id, now[id]!.x, now[id]!.width]).toEqual([id, c.x, c.width]);
    expect(await s.page.locator(".call:has(.mark.new)").evaluateAll((all) => [...new Set(all.map((c) => (c as HTMLElement).dataset.to))]))
      .toContain('["cpp:app::Buzzer::beep(int)"]');
    expect(s.errors).toEqual([]);
  } finally { await s.close(); }
});

const big = target("InfiniTime");
test.skipIf(!existsSync(big))("InfiniTime's SystemTask::Work, five calls deep", async () => {
  const s = await Session.open(big);
  try {
    await s.button("Sequence").click();
    await s.pick(pick, "SystemTask::Work");
    const started = Date.now();
    await s.page.getByLabel("Calls deep").fill("5");
    await expect.poll(async () => (await calls(s)).length, { timeout: 5000 }).toBeGreaterThan(800);
    expect(Date.now() - started).toBeLessThan(5000);
    expect(s.errors).toEqual([]);
  } finally { await s.close(); }
});
