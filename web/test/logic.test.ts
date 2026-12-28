import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, inject, test } from "vitest";
import { apply, tags, tidy } from "../src/filters";
import { step, type Doc, type History } from "../src/history";
import { arrange, fit, startSize, type Size } from "../src/layout";
import { Model } from "../src/model";
import { acceptRename, keepPlaces, openView, suggestRenames } from "../src/rules";
import type { Filters, Graph } from "../src/types";
import { inWords } from "../src/why";
// @ts-expect-error It has no types
import { make } from "../tools/types.mjs";

const load = (name: string) => new Model(JSON.parse(readFileSync(join(inject("work"), name, "graph.json"), "utf8")) as Graph);
const firmware = load("canopy-sample-firmware-v1"), sensor = load("canopy-sample-sensor-v1");
const show = (model: Model, filters: Filters, hidden: string[] = []) => {
  const shown = apply(model, filters, hidden);
  return {
    boxes: shown.boxes.map((b) => b.box.id.replace(/^cpp:|^rust:/, "")).sort(),
    members: shown.boxes.flatMap((b) => b.members.map((m) => m.name)).sort(),
    edges: shown.edges.map((e) => `${e.from} ${e.kind} ${e.to}`.replace(/cpp:|rust:/g, "")).sort(),
    matched: [...shown.matched],
  };
};

describe("filters", () => {
  test("by folder and namespace", () => {
    expect(show(firmware, { folders: ["src/drivers"] }).boxes).toEqual(["drivers::Display"]);
    expect(show(firmware, { folders: ["src/driver"] }).boxes).toEqual([]);
    expect(show(firmware, { namespaces: ["drivers"] }).boxes).toEqual(["drivers::Display", "drivers::Pin"]);
    expect(show(sensor, { namespaces: ["sensor::drivers"], hide_certainty: ["unknown"] }).boxes)
      .toEqual(["sensor::drivers::Sensor", "sensor::drivers::thermal::Config", "sensor::drivers::thermal::Thermal"]);
  });

  test("by name: a class keeps its members, a member keeps its class", () => {
    const task = show(firmware, { name: { text: "sensortask" } });
    expect(task.boxes).toEqual(["app::SensorTask"]);
    expect(task.members).toEqual(["SensorTask", "measure", "queue", "run"]);
    const tick = show(firmware, { name: { text: "tick" } });
    expect([tick.boxes, tick.members]).toEqual([["app::Thermostat"], ["tick"]]);
    expect(show(firmware, { name: { text: "^(Heater|Pin)$", pattern: true } }).boxes).toEqual(["app::Heater", "drivers::Pin", "app::RelayHeater", "app::Thermostat"].sort());
    expect(show(firmware, { name: { text: "(", pattern: true } }).boxes).toEqual([]);
  });

  test("by item type", () => {
    expect(show(firmware, { kinds: ["class"] }).members).toEqual([]);
    expect(show(firmware, { kinds: ["function"] })).toMatchObject({ boxes: ["functions:src/main.cpp"], members: ["main", "onAlarm"] });
    expect(show(firmware, { kinds: ["field"] }).boxes).not.toContain("app::Logger");
  });

  test("by visibility", () => {
    expect(show(firmware, { folders: ["src/drivers"], visibility: ["private"] }).members).toEqual(["row"]);
    expect(show(firmware, { visibility: ["protected"], kinds: ["field"] }).members).toEqual(["active"]);
  });

  test("by link type and certainty", () => {
    expect(show(firmware, { hide_links: ["uses", "calls"] }).edges).toEqual(["app::RelayHeater inherits app::Heater"]);
    expect(show(sensor, {}).boxes).toContain("external:fmt::Display");
    expect(show(sensor, { hide_certainty: ["unknown"] }).boxes).not.toContain("external:fmt::Display");
    const uses = "sensor::station::Station uses sensor::filter::Filter";
    expect(show(sensor, {}).edges).toContain(uses);
    expect(show(sensor, { hide_certainty: ["guessed"] }).edges).not.toContain(uses);
  });

  test("by distance, along the arrows that are on", () => {
    const near = { item: "cpp:app::Thermostat", steps: 1 }, hide: Filters = { hide_links: ["calls"] };
    expect(show(firmware, { near, ...hide }).boxes).toEqual(["app::ControlTask", "app::Heater", "app::Thermostat", "functions:src/main.cpp"]);
    expect(show(firmware, { near: { ...near, steps: 0 }, ...hide }).boxes).toEqual(["app::Thermostat"]);
    expect(show(firmware, { near: { ...near, steps: 2 }, ...hide }).boxes)
      .toEqual(["app::ControlTask", "app::Display", "app::Heater", "app::MessageQueue", "app::RelayHeater", "app::SensorTask",
        "app::Thermostat", "drivers::Display", "drivers::Pin", "functions:src/main.cpp"]);
    expect(show(firmware, { near, hide_links: ["calls", "uses"] }).boxes).toEqual(["app::Thermostat"]);
    expect(show(firmware, { near: { item: "cpp:gone", steps: 3 } }).boxes).toEqual([]);
  });

  test("combine, and hidden items still count as matched", () => {
    const f: Filters = { folders: ["src"], namespaces: ["app"], kinds: ["class"], name: { text: "display" } };
    expect(show(firmware, f)).toMatchObject({ boxes: ["app::Display"], members: [], matched: ["cpp:app::Display"] });
    expect(show(firmware, f, ["cpp:app::Display"])).toMatchObject({ boxes: [], matched: ["cpp:app::Display"] });
  });

  test("each filter is one tag, and removing it leaves the others", () => {
    const f: Filters = { folders: ["src", "src/drivers"], kinds: ["class"], near: { item: "cpp:app::Heater", steps: 2 }, hide_links: ["calls"] };
    const all = tags(f, firmware);
    expect(all.map((t) => t.text)).toEqual(["Within 2 steps of Heater", "Folder src", "Folder src/drivers", "Only classes", "No “calls” links"]);
    expect(all[1]!.without).toEqual({ ...f, folders: ["src/drivers"] });
    let left = f;
    while (tags(left, firmware).length) left = tags(left, firmware)[0]!.without;
    expect(left).toEqual({});
    expect(tidy({ folders: [], name: { text: "" } })).toEqual({});
  });
});

describe("layout", () => {
  const overlap = (layout: Record<string, { x: number; y: number; width?: number; height?: number }>) => {
    const all = Object.entries(layout);
    return all.flatMap(([a, r], i) => all.slice(i + 1).filter(([, s]) =>
      r.x < s.x + s.width! && s.x < r.x + r.width! && r.y < s.y + s.height! && s.y < r.y + r.height!).map(([b]) => `${a} ${b}`));
  };
  const sizes = (model: Model) => {
    const shown = apply(model, {});
    return { shown, sizes: new Map<string, Size>(shown.boxes.map((b) => [b.box.id, startSize(b, shown.boxes.length)])) };
  };

  test("places every box, with no overlap, the same way each time", async () => {
    for (const model of [firmware, sensor]) {
      const { shown, sizes: all } = sizes(model);
      const layout = await arrange(all, shown.edges);
      expect(Object.keys(layout).sort()).toEqual([...all.keys()].sort());
      expect(overlap(layout)).toEqual([]);
      expect(await arrange(all, shown.edges)).toEqual(layout);
    }
  });

  test("new boxes get a free spot and nothing else moves", async () => {
    const { shown, sizes: all } = sizes(firmware);
    const layout = await arrange(all, shown.edges);
    const missing = ["cpp:app::Heater", "cpp:app::Logger", "cpp:drivers::Pin"];
    const kept = Object.fromEntries(Object.entries(layout).filter(([id]) => !missing.includes(id)));
    const added = fit(all, kept, shown.edges);
    expect(Object.keys(added).sort()).toEqual([...missing].sort());
    expect(overlap({ ...kept, ...added })).toEqual([]);
  });
});

test("undo and redo", () => {
  const doc: Doc = { diagram: "class", view: null, filters: {}, hidden: [], layout: {}, arranged: false, known: null, members: {}, depth: 3, only: "all", skip: [] };
  let h: History = { past: [], now: doc, future: [] };
  h = step(h, { type: "set", change: { filters: { folders: ["src"] } } });
  h = step(h, { type: "amend", change: { layout: { a: { x: 1, y: 1 } } } });
  h = step(h, { type: "set", change: { hidden: ["a"] } });
  const latest = h.now;
  h = step(h, { type: "undo" });
  expect(h.now).toMatchObject({ hidden: [], filters: { folders: ["src"] }, layout: { a: { x: 1, y: 1 } } });
  h = step(h, { type: "undo" });
  expect(h.now).toBe(doc);
  expect(step(h, { type: "undo" })).toBe(h);
  h = step(step(h, { type: "redo" }), { type: "redo" });
  expect(h.now).toBe(latest);
  h = step(step(h, { type: "undo" }), { type: "set", change: { hidden: ["b"] } });
  expect(h.future).toEqual([]);
});

describe("venation's rules for saved views", () => {
  test("new and gone", () => {
    expect(openView(["b", "a", "é"], ["a", "n", "c"], ["n", "a"])).toEqual({ new: ["n"], gone: ["b", "é"] });
  });

  test("saving keeps the places of what's shown", () => {
    expect(keepPlaces({ b: 1, a: 2, c: 3 }, ["c", "b", "x"])).toEqual([["b", 1], ["c", 3]]);
  });

  test("the old place wins, wherever it is in the list", () => {
    const moves: [string, string][] = [["Old", "New"], ["Old::In", "New::In"]], exist = ["New", "New::In", "z"];
    for (const places of [{ "New::In": 1, "Old::In": 2, z: 3 }, { "Old::In": 2, "New::In": 1, z: 3 }] as Record<string, number>[]) {
      expect(acceptRename(exist, moves, { known: ["Old", "Old::In", "z"], hidden: [], places }))
        .toEqual({ known: ["New", "New::In", "z"], hidden: [], places: { "New::In": 2, z: 3 } });
    }
    expect(acceptRename(["Old", "New"], moves, { known: [], hidden: [], places: {} })).toBeNull();
  });

  test("suggests a rename only if more than half the members match", () => {
    const pair = (old: string, to: string, shared: number) => ({ old, new: to, shared, before: 4, after: 4, same_title: false });
    const pairs = [pair("a", "x", 3), pair("a", "y", 4), pair("c", "z", 2)];
    expect(suggestRenames(pairs)).toEqual([pairs[1]]);
  });
});

describe("the graph format", () => {
  test("its types are the ones venation's schema gives", () => {
    expect(readFileSync(new URL("../src/graph.ts", import.meta.url), "utf8")).toBe(make());
  });

  test("a virtual call is put into the words of its language", () => {
    expect(inWords("virtual", "rust:app::run()")).toBe("trait method, any type with this trait may run");
    expect(inWords("virtual", "zig:run()")).toBe("another method may run instead");
    expect(inWords("ending", "cpp:run()")).toBe("matched by the end of its name only");
    expect(inWords(undefined, "cpp:run()")).toBeUndefined();
  });
});
