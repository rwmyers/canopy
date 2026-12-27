import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, inject, test } from "vitest";
import type { View } from "../src/types";
import { Session } from "./browser";

const git = (code: string, ...args: string[]) => execFileSync("git", ["-C", code, "-c", "advice.detachedHead=false", ...args], { stdio: "pipe" });

/** A view is saved on v1. Then the code moves to v2, the same target is scanned again, and the view is opened. */
async function acrossVersions(name: string, prepare: (s: Session) => Promise<void>, check: (s: Session, before: Before) => Promise<void>) {
  const work = mkdtempSync(join(inject("work"), "views-"));
  const code = join(work, name), target = join(work, "target");
  execFileSync("git", ["clone", "-q", "-c", "advice.detachedHead=false", "--branch", "v1", resolve(import.meta.dirname, "../../..", name), code]);
  execFileSync(inject("canopy"), ["scan", code, "--out", target]);
  const s = await Session.open(target);
  try {
    await prepare(s);
    await s.button("Views").click();
    await s.page.getByLabel("Name of the view").fill("Overview");
    await s.button("Save").click();
    await s.button("View: Overview").waitFor();
    const before = { places: await s.places(), file: join(target, "views/overview.json") };
    git(code, "checkout", "-q", "v2");
    execFileSync(inject("canopy"), ["scan", "--out", target]);
    await s.reset();
    await s.button("Views").click();
    await s.button("Overview").click();
    await s.settled();
    await check(s, before);
    expect(s.errors).toEqual([]);
  } finally { await s.close(); }
}
interface Before { places: Awaited<ReturnType<Session["places"]>>; file: string }

const marked = async (s: Session, mark: "new" | "gone") => ({
  boxes: await s.page.locator(`.box[data-mark=${mark}]`).evaluateAll((all) => all.map((b) => (b as HTMLElement).dataset.box!).sort()),
  members: await s.page.locator(`.box:not([data-mark]) .member:has(.mark.${mark})`).evaluateAll((all) =>
    all.map((m) => (m as HTMLElement).dataset.item ?? (m as HTMLElement).dataset.gone!).sort()),
});
const pickPlaces = (all: Before["places"], ids: string[]) => Object.fromEntries(ids.map((id) => [id, all[id]]));
const all = async (s: Session) => { await s.button("src").click(); await s.settled(); };

async function moveSome(s: Session, id: string) {
  const head = (await s.box(id).locator("header").boundingBox())!;
  await s.drag({ x: head.x + head.width / 2, y: head.y + 8 }, 0, -70);
}

describe("a view saved on v1 opens on v2", () => {
  test("C++: exactly the right items are new and gone, and nothing else moved", async () => {
    await acrossVersions("canopy-sample-firmware", async (s) => {
      await all(s);
      await moveSome(s, "cpp:app::RelayHeater");
      await moveSome(s, "cpp:drivers::Pin");
    }, async (s, before) => {
      expect(await marked(s, "new")).toEqual({ boxes: ["cpp:app::Buzzer", "cpp:app::SolidStateHeater"], members: [] });
      expect(await marked(s, "gone")).toEqual({ boxes: ["cpp:app::Logger", "cpp:app::RelayHeater"], members: [] });
      const now = await s.places();
      expect(Object.keys(before.places).length).toBe(14);
      expect(pickPlaces(now, Object.keys(before.places))).toEqual(before.places); // Pin.h moved to another folder, and Pin stayed put

      // The rename is only suggested
      const rename = s.page.locator(".rename");
      expect(await rename.allInnerTexts()).toEqual([expect.stringMatching(/^RelayHeater may now be SolidStateHeater\. 3 of 3 members match\./)]);
      await s.button("Same class, keep its place").click(); await s.settled();
      expect((await s.places())["cpp:app::SolidStateHeater"]).toEqual(before.places["cpp:app::RelayHeater"]);
      expect(await marked(s, "new")).toEqual({ boxes: ["cpp:app::Buzzer"], members: [] });
      expect(await marked(s, "gone")).toEqual({ boxes: ["cpp:app::Logger"], members: [] });
      await s.button("Undo").click(); await s.settled();
      expect(await s.places()).toEqual(now);
      await s.button("Redo").click(); await s.settled();

      await s.box("cpp:app::Logger").getByRole("button", { name: "Dismiss" }).click(); await s.settled();
      expect((await marked(s, "gone")).boxes).toEqual([]);

      // Saving again clears the marks, and keeps the places
      const last = await s.places();
      await s.page.locator(".views > button").click();
      await s.button("Save").click(); await s.settled();
      await expect.poll(() => marked(s, "new")).toEqual({ boxes: [], members: [] });
      const view = JSON.parse(readFileSync(before.file, "utf8")) as View;
      expect(view.known).toContain("cpp:app::SolidStateHeater");
      expect(view.known).not.toContain("cpp:app::Logger");
      await s.reset();
      await s.button("Views").click(); await s.button("Overview").click(); await s.settled();
      expect(await s.places()).toEqual(last);
      expect(await s.page.locator(".notice").count()).toBe(0);
    });
  });

  test("Rust: a moved file counts as a rename, and changed members are marked too", async () => {
    await acrossVersions("canopy-sample-sensor", all, async (s, before) => {
      const station = "rust:sensor::station::Station";
      expect(await marked(s, "new")).toEqual({
        boxes: ["rust:sensor::alarm::Alarm", "rust:sensor::filter::Smoother", "rust:sensor::station::limits::Limits"],
        members: [`${station}::faults()`],
      });
      expect(await marked(s, "gone")).toEqual({
        boxes: ["rust:sensor::counter::FaultCounter", "rust:sensor::filter::Averager", "rust:sensor::limits::Limits"],
        members: [`${station}::faults`],
      });
      expect(pickPlaces(await s.places(), Object.keys(before.places))).toEqual(before.places);
      expect((await s.page.locator(".rename span").allInnerTexts()).sort()).toEqual([
        "Averager may now be Smoother. 4 of 4 members match.",
        "Limits may now be Limits in src/station/limits.rs. 3 of 3 members match.",
      ]);
      await s.button("Not the same").first().click();
      expect(await s.page.locator(".rename").count()).toBe(1);
      await s.button("Same class, keep its place").click(); await s.settled();
      expect((await marked(s, "new")).boxes.length).toBe(2);
    });
  });

  test("a view around a class that was renamed", async () => {
    await acrossVersions("canopy-sample-firmware", (s) => s.pick("Find a class, function or folder", "RelayHeater"), async (s, before) => {
      expect(await marked(s, "gone")).toEqual({ boxes: ["cpp:app::RelayHeater"], members: [] });
      expect(await s.places()).toEqual(before.places); // Heater and Pin are still there
      await s.button("Same class, keep its place").click(); await s.settled();
      expect(await marked(s, "gone")).toEqual({ boxes: [], members: [] });
      expect(await s.boxes()).toEqual(["cpp:app::Heater", "cpp:app::SolidStateHeater", "cpp:drivers::Pin", "functions:src/main.cpp"]);
      expect(await s.tags()).toContain("Within 1 step of SolidStateHeater");
    });
  });
});

/** Scans `before`, saves a view of everything, then scans `after` and opens the view. */
async function acrossCode(before: string, after: string, check: (s: Session, before: Before["places"]) => Promise<void>) {
  const work = mkdtempSync(join(inject("work"), "code-")), code = join(work, "code"), target = join(work, "target");
  mkdirSync(join(code, "src"), { recursive: true });
  writeFileSync(join(code, "src/heat.cpp"), before);
  execFileSync(inject("canopy"), ["scan", code, "--out", target]);
  const s = await Session.open(target);
  try {
    await all(s);
    await moveSome(s, "cpp:Relay::Settings");
    await s.button("Views").click();
    await s.page.getByLabel("Name of the view").fill("Overview");
    await s.button("Save").click();
    await s.button("View: Overview").waitFor();
    const places = await s.places();
    writeFileSync(join(code, "src/heat.cpp"), after);
    execFileSync(inject("canopy"), ["scan", "--out", target]);
    await s.reset();
    await s.button("Views").click();
    await s.button("Overview").click(); await s.settled();
    await check(s, places);
    expect(s.errors).toEqual([]);
  } finally { await s.close(); }
}

test("a renamed class takes its inner class along, and both old places win", async () => {
  const code = (name: string) => `
    class Pin { public: void set(bool on); };
    class ${name} {
    public:
      class Settings { public: int limit; int delay; void reset(); };
      void on(); void off(); void update();
      Settings settings; Pin pin;
    };`;
  await acrossCode(code("Relay"), code("SolidState"), async (s, before) => {
    // The new inner class has a box of its own by now, in a free spot
    expect(await marked(s, "new")).toEqual({ boxes: ["cpp:SolidState", "cpp:SolidState::Settings"], members: [] });
    expect(await marked(s, "gone")).toEqual({ boxes: ["cpp:Relay", "cpp:Relay::Settings"], members: [] });
    expect((await s.places())["cpp:SolidState::Settings"]).not.toEqual(before["cpp:Relay::Settings"]);
    const rename = s.page.locator(".rename", { hasText: "SolidState" });
    await rename.getByRole("button", { name: "Same class, keep its place" }).click(); await s.settled();
    const now = await s.places();
    expect(now["cpp:SolidState"]).toEqual(before["cpp:Relay"]);
    expect(now["cpp:SolidState::Settings"]).toEqual(before["cpp:Relay::Settings"]);
    expect(now["cpp:Pin"]).toEqual(before["cpp:Pin"]);
    expect(Object.keys(now).length).toBe(3);
    expect(await marked(s, "new")).toEqual({ boxes: [], members: [] });
    expect(await marked(s, "gone")).toEqual({ boxes: [], members: [] });
  });
});

test("a saved view matches what was on screen, and can be deleted", async () => {
  const work = mkdtempSync(join(inject("work"), "one-"));
  execFileSync(inject("canopy"), ["scan", join(inject("work"), "v1/canopy-sample-firmware"), "--out", work]);
  const s = await Session.open(work);
  try {
    await s.pick("Find a class, function or folder", "Thermostat");
    await s.page.getByLabel("Fields", { exact: true }).uncheck(); await s.settled();
    await s.button("Views").click();
    await s.page.getByLabel("Name of the view").fill("Heat / all");
    await s.button("Save").click();
    await s.button("View: Heat / all").waitFor();
    const view = JSON.parse(readFileSync(join(work, "views/heat-all.json"), "utf8")) as View;
    expect(view.filters).toEqual({ near: { item: "cpp:app::Thermostat", steps: 1 }, kinds: ["class", "function", "method"], hide_links: ["calls"], hide_certainty: ["unknown"] });
    const places = await s.places();
    expect(view.layout).toEqual(places);
    expect(view.known).toContain("cpp:app::Heater::on()");
    expect(view.known).not.toContain("cpp:app::Heater::active");
    await s.page.locator(".views > button").click();
    await s.button("Delete Heat / all").click();
    await s.button("Delete it").click();
    await s.page.getByText("No saved views yet.").waitFor();
    expect(s.errors).toEqual([]);
  } finally { await s.close(); }
});
