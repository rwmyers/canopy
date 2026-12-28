// Two scans compared, with `canopy diff`. Only the Rust version has it.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterAll, beforeAll, describe, expect, inject, test } from "vitest";
import { mergeLines, narrow } from "../src/compare";
import { apply } from "../src/filters";
import { Model } from "../src/model";
import { sequence, type Node } from "../src/sequence";
import type { Graph } from "../src/types";
import { Session, start } from "./browser";

const target = (name: string, tag: string) => join(inject("work"), `canopy-sample-${name}-${tag}`);
const alone = (name: string, tag: string) => new Model(JSON.parse(readFileSync(join(target(name, tag), "graph.json"), "utf8")) as Graph);
async function merged(name: string, old: string, now: string): Promise<Model> {
  const { server, url } = await start(["diff", target(name, old), target(name, now)]);
  try { return new Model(((await (await fetch(`${url}api/graph`)).json()) as { graph: Graph }).graph); } finally { server.kill(); }
}

test("lines that came and went", () => {
  const say = (a: string, b: string) => mergeLines({ line: 5, lines: a.split("") }, { line: 50, lines: b.split("") })
    .map((l) => `${{ added: "+", removed: "-" }[l.change!] ?? ""}${l.text}${l.line}`).join(" ");
  expect(say("abc", "abc")).toBe("a50 b51 c52");
  expect(say("abcd", "axcde")).toBe("a50 -b6 +x51 c52 d53 +e54");
  expect(say("", "a")).toBe("+a50");
  expect(say("ab", "")).toBe("-a5 -b6");
});

test("a call that moved into a new branch says so, but not under a call that's new", () => {
  const item = (name: string) => ({ id: `cpp:${name}()`, kind: "function" as const, name, params: [], at: [{ file: "a.cpp", line: 1, end: 1, role: "definition" as const }] });
  const call = (text: string, to: string[], change?: string) => ({ step: "call", line: 1, text, to, certainty: to.length ? "certain" : "unknown", ...(change && { change }) });
  const moved = [call("b()", [], "moved_out"), { step: "if", line: 1, condition: "x", change: "added", then: [call("b()", [], "moved_in"), call("c()", [], "added")] }];
  const graph = {
    format: "venation", version: 1, project: "p", files: [{ path: "a.cpp", language: "cpp", parse_errors: 0 }], items: [item("f"), item("g")], links: [],
    bodies: { "cpp:f()": moved, "cpp:g()": [call("f()", ["cpp:f()"], "added")] }, old: { project: "p" }, renames: [], suggestions: [],
  } as unknown as Graph;
  const say = (nodes: Node[]): string[] => nodes.flatMap((n) => [`${n.change} ${n.type === "call" ? n.step.text : n.type}`, ...(n.type === "call" ? say(n.inner) : n.type === "frame" ? n.parts.flatMap((p) => say(p.nodes)) : [])]);
  const model = new Model(graph), ask = (start: string) => say(sequence(model, { start, depth: 3, filters: {} }).nodes);
  expect(ask("cpp:f()")).toEqual(["moved_out b()", "added frame", "moved_in b()", "added c()"]);
  expect(ask("cpp:g()")).toEqual(["added f()", "added frame", "added b()", "added c()"]);
});

// Small merged graphs, for what the samples don't have
const place = [{ file: "a.cpp", line: 1, end: 1, role: "definition" }];
const klass = (name: string, change?: string) => ({ id: `cpp:${name}`, kind: "class", name, form: "class", at: place, ...(change && { change }) });
const func = (name: string) => ({ id: `cpp:${name}()`, kind: "function", name, params: [], at: place });
const link = (kind: string, from: string, to: string, certainty = "certain", more = {}) => ({ kind, from: `cpp:${from}`, to: `cpp:${to}`, certainty, ...more });
const small = (items: object[], links: object[], bodies: object = {}) => new Model({
  format: "venation", version: 1, project: "p", files: [{ path: "a.cpp", language: "cpp", parse_errors: 0 }], items, links, bodies,
  old: { project: "p" }, renames: [], suggestions: [],
} as unknown as Graph);

test("another base class is a change of the class, but a field's own link isn't", () => {
  const field = { id: "cpp:B::x", kind: "field", name: "x", declared_in: "cpp:B", at: place };
  const model = small([klass("A"), klass("B"), field, klass("Base")],
    [link("inherits", "A", "Base", "certain", { change: "added" }), link("uses", "B", "Base", "certain", { via: field.id, change: "added" })]);
  expect(["A", "B", "Base"].map((n) => model.boxChange(`cpp:${n}`))).toEqual(["changed", undefined, undefined]);
});

test("an arrow that got more certain is one arrow", () => {
  const say = (links: object[]) => small([klass("A"), klass("B")], links).edges.map((e) => [e.certainty, e.change, e.was]);
  expect(say([link("uses", "A", "B", "certain", { change: "changed", was: { certainty: "guessed" } })])).toEqual([["certain", "changed", "guessed"]]);
  // The guessed one is in both, but only the old scan has nothing better
  const guess = link("uses", "A", "B", "guessed");
  expect(say([guess, link("uses", "A", "B", "certain", { change: "added" })])).toEqual([["certain", "changed", "guessed"]]);
  expect(say([guess, link("uses", "A", "B", "certain", { change: "removed" })])).toEqual([["guessed", "changed", "certain"]]);
  expect(say([guess, link("uses", "A", "B")])).toEqual([["certain", undefined, undefined]]);
});

test("neighbors are on either side of a change, without the arrows between them", () => {
  const model = small(["From", "Changed", "To", "Far"].map((n) => klass(n, n === "Changed" ? "changed" : undefined)),
    [link("uses", "From", "Changed"), link("uses", "Changed", "To"), link("uses", "From", "To"), link("uses", "To", "Far")]);
  const say = (only: "near" | "changes" | "all") => {
    const some = narrow(model, apply(model, {}), only, []);
    return [some.boxes.map((b) => b.box.title).sort().join(" "), some.edges.map((e) => `${e.from}>${e.to}`.replaceAll("cpp:", "")).sort().join(" ")];
  };
  expect(say("near")).toEqual(["Changed From To", "Changed>To From>Changed"]);
  expect(say("changes")).toEqual(["Changed", ""]);
  expect(say("all")).toEqual(["Changed Far From To", "Changed>To From>Changed From>To To>Far"]);
});

test("under a call that came or went, a method reads as it did in that scan", () => {
  const call = (text: string, to: string[] = [], more = {}) => ({ step: "call", line: 1, text, to, certainty: to.length ? "certain" : "unknown", ...more });
  const model = small([func("old"), func("now"), func("f")], [], {
    "cpp:old()": [call("f()", ["cpp:f()"], { change: "removed" })],
    "cpp:now()": [call("f()", ["cpp:f()"], { change: "added" })],
    "cpp:f()": [{ step: "if", line: 1, condition: "b", change: "changed", was: { condition: "a" }, then: [call("x()")], else: [call("y()", [], { change: "added" })] }],
  });
  const frame = (start: string) => {
    const [first] = sequence(model, { start, depth: 3, filters: {} }).nodes;
    const [inside] = first!.type === "call" ? first!.inner : [];
    return inside?.type === "frame" ? [inside.label, inside.parts.map((p) => `${p.label}: ${p.nodes.length}`)] : [];
  };
  expect(frame("cpp:old()")).toEqual(["a", [": 1"]]);
  expect(frame("cpp:now()")).toEqual(["b", [": 1", "else: 1"]]);
});

describe.skipIf(!process.env.CANOPY_RUST).each([["firmware", "v1", "v2"], ["firmware", "v2", "v1"], ["firmware", "v2", "v3"], ["sensor", "v1", "v2"], ["notes", "v1", "v2"]])("%s %s to %s", (name, old, now) => {
  let both: Model;
  beforeAll(async () => { both = await merged(name, old, now); });

  // A diagram of both, read as one of the two, has to be the diagram that scan has by itself
  const kept = (side: "old" | "new", change?: string) => !change || !(side === "old" ? ["added", "moved_in"] : ["removed", "moved_out"]).includes(change);
  const rows = (nodes: Node[], side: "old" | "new", depth = 0): string[] => nodes.flatMap((n) => {
    if (!kept(side, n.change)) return [];
    const pad = "  ".repeat(depth), said = (now: string, was?: string) => (side === "old" ? was ?? now : now);
    if (n.type === "return") return [`${pad}return ${said(n.text ?? "", n.was)}`];
    if (n.type === "call") return [`${pad}call ${said(n.step.text, n.was)} => ${n.to ?? ""} ${n.closed ?? ""}`, ...rows(n.inner, side, depth + 1)];
    const parts = n.parts.filter((p) => kept(side, p.change)).map((p) => [`${pad} | ${said(p.label, p.was)}`, ...rows(p.nodes, side, depth + 1)]);
    return parts.some((p) => p.length > 1) ? [`${pad}${n.kind} ${said(n.label, n.was)}`, ...parts.flat()] : [];
  });

  test.each(["old", "new"] as const)("every flow has the whole %s flow in it", (side) => {
    const one = alone(name, side === "old" ? old : now);
    let compared = 0;
    for (const id of Object.keys(one.graph.bodies)) {
      const question = { start: id, depth: 4, filters: {} };
      expect(rows(sequence(both, question).nodes, side), id).toEqual(rows(sequence(one, question).nodes, side));
      compared++;
    }
    expect(compared).toBeGreaterThanOrEqual(10);
  });

  test.each(["old", "new"] as const)("the arrows have all the %s arrows in them", (side) => {
    const one = alone(name, side === "old" ? old : now);
    const say = (m: Model) => m.edges.filter((e) => kept(side, e.change === "changed" ? undefined : e.change))
      .map((e) => `${e.from} ${e.kind} ${(side === "old" && e.was) || e.certainty} ${e.to}`).sort();
    expect(say(both)).toEqual(say(one));
  });

  test("leaving out what's the same leaves every change", () => {
    const signs = (nodes: Node[]): string[] => nodes.flatMap((n) => [
      ...(n.change ? [`${n.change} ${n.type} ${n.type === "call" ? n.step.text : n.type === "frame" ? n.label : n.text}`] : []),
      ...(n.type === "call" ? signs(n.inner) : n.type === "frame" ? n.parts.flatMap((p) => [...(p.change ? [`${p.change} part ${p.label}`] : []), ...signs(p.nodes)]) : []),
    ]);
    for (const id of Object.keys(both.graph.bodies)) {
      const question = { start: id, depth: 4, filters: {} };
      const all = sequence(both, question), some = sequence(both, { ...question, changes: true });
      expect(signs(some.nodes), id).toEqual(signs(all.nodes));
      expect(some.calls + some.rest).toBe(all.calls);
    }
  });
});

describe.skipIf(!process.env.CANOPY_RUST)("in the browser", () => {
  let s: Session;
  beforeAll(async () => { s = await Session.diff(target("firmware", "v1"), target("firmware", "v2")); });
  afterAll(async () => { await s.close(); });
  const marks = () => s.page.locator(".box").evaluateAll((all) => Object.fromEntries(all.map((b) => [(b as HTMLElement).dataset.box!.replace("cpp:", ""), (b as HTMLElement).dataset.change ?? ""])));
  const entry = (id: string) => s.page.locator(`.change-list .go[title="${id}"]`).last();
  const flow = (id: string) => s.page.locator(".changed li", { has: s.page.locator(`> .go[title="${id}"]`) }).last().getByRole("button", { name: "Flow" }).click();
  const calls = () => s.page.locator(".call").evaluateAll((all) => all.map((c) => `${(c as HTMLElement).dataset.change ?? "same"} ${c.querySelector(":scope > span")!.textContent}`));

  test("starts with what changed and its neighbors", async () => {
    await s.reset(); await s.settled();
    expect(await marks()).toEqual({
      "app::Buzzer": "added", "app::SolidStateHeater": "added", "app::Logger": "removed", "app::RelayHeater": "removed",
      "app::ControlTask": "changed", "drivers::Pin": "changed", "functions:src/main.cpp": "changed", "app::Thermostat": "targets",
      "app::Heater": "", "app::Display": "", "app::MessageQueue": "", "app::SensorTask": "", "drivers::Display": "",
    });
    // Only the members that changed, and how many didn't
    expect(await s.box("cpp:app::ControlTask").locator(".member").count()).toBe(1);
    expect(await s.box("cpp:app::ControlTask").locator(".rest").innerText()).toBe("7 unchanged");
    expect(await s.page.locator("path.link.inherits.added").count()).toBe(1);
    expect(await s.page.locator("path.link.inherits.removed").count()).toBe(1);
    expect(await s.page.locator(".views, .chat").count()).toBe(0);
    expect(s.errors).toEqual([]);
  });

  test("shows less, or everything", async () => {
    await s.reset();
    await s.page.getByLabel("Changes only").check(); await s.settled();
    expect(Object.values(await marks())).not.toContain("");
    expect((await s.boxes()).length).toBe(8);
    await s.page.locator(".choices label", { hasText: "Removed" }).locator("input").uncheck(); await s.settled();
    expect((await s.boxes()).length).toBe(6);
    await s.button("Undo").click(); await s.settled();
    expect((await s.boxes()).length).toBe(8);
    await s.page.getByLabel("Everything").check(); await s.settled();
    expect(await s.box("cpp:app::ControlTask").locator(".member").count()).toBe(8);
    expect(await s.box("cpp:app::ControlTask").locator(".rest").count()).toBe(0);
  });

  test("a rename is only a suggestion until it's accepted, and can be taken back", async () => {
    await s.reset(); await s.settled();
    const before = await marks();
    await s.button("Same one").click();
    await expect.poll(async () => (await marks())["app::SolidStateHeater"]).toBe("changed");
    await s.settled();
    const after = await marks();
    expect(after["app::RelayHeater"]).toBeUndefined();
    expect(after["app::Thermostat"]).toBe("");
    await entry("cpp:app::SolidStateHeater").click();
    expect(await s.page.locator(".detail-panel [data-field=name] dd").innerText()).toMatch(/RelayHeater\s*→\s*SolidStateHeater/);
    // The old source comes from the old id
    await expect.poll(() => s.page.locator(".detail-panel pre .removed").first().innerText()).toContain("class RelayHeater");
    await s.button("Separate again").click();
    await expect.poll(async () => await marks()).toEqual(before);
    await s.button("Not the same").click();
    expect(await s.button("Same one").count()).toBe(0);
  });

  test("a flow has the old and the new calls in order", async () => {
    await s.reset();
    await flow("cpp:main()");
    await s.page.locator(".call").first().waitFor();
    expect(await calls()).toEqual([
      "removed app::RelayHeater heater(pin)", "added app::SolidStateHeater heater(pin)",
      "same run()",
      // It isn't followed any deeper, and what it leads to can switch on another heater now
      "same handle(message)", "removed line(error.what())", "added show(error.what())",
      "added app::Buzzer buzzer(pin)", "added beep(handled)", "added set(true)", "added set(false)",
    ]);
    await s.page.getByLabel("Everything").check();
    await expect.poll(async () => (await calls()).length).toBeGreaterThan(15);
    expect((await calls()).filter((c) => !c.startsWith("same")).length).toBe(8);
  });

  test("the flow stays when its method is renamed", async () => {
    await s.reset();
    await s.button("Sequence").click();
    await s.page.getByRole("combobox", { name: "Starting method", exact: true }).fill("RelayHeater::on");
    await s.page.getByRole("option").first().click();
    await expect.poll(calls).toEqual(["removed on()", "removed set(active)"]);
    await s.button("Same one").click();
    await expect.poll(() => s.page.locator(".chosen").innerText()).toContain("SolidStateHeater::on()");
    expect(await s.page.locator(".canvas .notice").innerText()).toContain("Nothing in this flow changed");
  });

  test("the details say what was different, and show both sources", async () => {
    await s.reset(); await s.settled();
    await entry("cpp:drivers::Pin").click();
    expect(await s.page.locator(".detail-panel [data-field=at] dd").innerText()).toMatch(/src\/Pin\.h\s*→\s*src\/drivers\/Pin\.h/);
    await entry("cpp:app::ControlTask::run()").click();
    const changed = (kind: string) => s.page.locator(`.detail-panel pre .${kind}`).allInnerTexts().then((all) => all.map((t) => t.trim()));
    await expect.poll(() => changed("removed")).toEqual(["Logger::line(error.what());"]);
    expect(await changed("added")).toEqual(["display.show(error.what());"]);
    await entry("cpp:app::Logger").click();
    await expect.poll(() => s.page.locator(".detail-panel pre").first().innerText()).toContain("Logger");
    expect(await s.page.locator(".detail-panel .problem").count()).toBe(0);
    // A call that only the older scan has
    await flow("cpp:app::ControlTask::run()");
    await s.page.locator(".call[data-change=removed]").first().click();
    expect(await s.page.locator(".detail-panel .what").innerText()).toContain("as in the older scan");
    await expect.poll(() => s.page.locator(".detail-panel .here").innerText()).toContain("Logger::line");
    expect(s.errors).toEqual([]);
  });

  test("a call that goes elsewhere is drawn to both targets", async () => {
    const other = await Session.diff(target("sensor", "v1"), target("sensor", "v2"));
    try {
      await other.page.locator(".changed li", { has: other.page.locator('> .go[title="rust:sensor::station::Station::poll(u32)"]') }).last().getByRole("button", { name: "Flow" }).click();
      const pair = other.page.locator(".call", { hasText: "contains(value)" });
      await pair.first().waitFor();
      expect(await pair.evaluateAll((all) => all.map((c) => `${(c as HTMLElement).dataset.change} ${(c as HTMLElement).dataset.column}`)))
        .toEqual(["removed rust:sensor::limits::Limits", "added rust:sensor::station::limits::Limits"]);
      // One that has the same first target, but another choice
      await other.page.locator(".call", { hasText: "push(value)" }).first().click();
      expect(await other.page.locator("[data-before] li").allInnerTexts()).toEqual(["Filter::push(f32): f32", "Averager::push(f32): f32"]);
      expect(other.errors).toEqual([]);
    } finally { await other.close(); }
  });

  test("only comments, and nothing at all", async () => {
    const comments = await Session.diff(target("firmware", "v2"), target("firmware", "v3"));
    try {
      await comments.settled();
      const kinds = await comments.page.locator(".box").evaluateAll((all) => [...new Set(all.map((b) => (b as HTMLElement).dataset.change))]);
      expect(kinds).toEqual(["doc"]);
      await comments.page.locator('.change-list .go[title="cpp:app::Heater"]').click();
      expect(await comments.page.locator(".detail-panel [data-field=doc] .doc").innerText()).toBe("It had none.");
      await comments.page.locator(".choices label", { hasText: "Comment" }).locator("input").uncheck();
      expect(await comments.page.locator(".change-list .hint").innerText()).toContain("Nothing of the kinds");
    } finally { await comments.close(); }
    const same = await Session.diff(target("firmware", "v2"), target("firmware", "v2"));
    try {
      expect(await same.page.locator(".start h2").innerText()).toBe("Nothing changed");
      await same.button("Show everything").click(); await same.settled();
      expect((await same.boxes()).length).toBeGreaterThan(10);
      expect(same.errors).toEqual([]);
    } finally { await same.close(); }
  });
});
