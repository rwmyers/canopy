import { join } from "node:path";
import { afterAll, beforeAll, beforeEach, expect, inject, test } from "vitest";
import { Session } from "./browser";

let s: Session;
beforeAll(async () => { s = await Session.open(join(inject("work"), "canopy-sample-firmware-v1")); });
afterAll(async () => { await s?.close(); });
beforeEach(() => s.reset());
const HEATER = "cpp:app::Heater";
const heater = () => s.pick("Find a class, function or folder", "Heater");

test("starts by asking for one class or folder", async () => {
  await s.page.getByText("What do you want to look at?").waitFor();
  expect(await s.boxes()).toEqual([]);
});

test("shows a class with its neighbours, fields, methods and arrows", async () => {
  await s.pick("Class, function or folder", "Heater");
  expect(await s.boxes()).toEqual([HEATER, "cpp:app::RelayHeater", "cpp:app::Thermostat"]);
  expect(await s.box(HEATER).locator(".member").allInnerTexts().then((t) => t.map((x) => x.replace(/\s+/g, " "))))
    .toEqual(["# active: bool", "+ ~Heater()", "+ on()", "+ off()"]);
  expect(await s.page.locator(".react-flow__edge").count()).toBe(2);
});

test("a function uses what its parameters and variables name", async () => {
  await s.pick("Find a class, function or folder", "main");
  expect(await s.tags()).toContain("No “calls” links");
  expect(await s.boxes()).toEqual(["cpp:app::ControlTask", "cpp:app::Display", "cpp:app::MessageQueue", "cpp:app::RelayHeater",
    "cpp:app::SensorTask", "cpp:app::Thermostat", "cpp:drivers::Display", "cpp:drivers::Pin", "functions:src/main.cpp"]);
  expect(await s.page.locator('.react-flow__edge[data-id*="functions:src/main.cpp >"]').count()).toBe(8);
});

test("moves and resizes a box, and undoes both", async () => {
  await heater();
  const start = await s.places();
  const head = (await s.box(HEATER).locator("header").boundingBox())!;
  await s.drag({ x: head.x + head.width / 2, y: head.y + 12 }, 60, 110);
  const moved = await s.places();
  expect(moved[HEATER]!.y).toBeGreaterThan(start[HEATER]!.y + 40);
  expect({ ...moved, [HEATER]: 0 }).toEqual({ ...start, [HEATER]: 0 });

  await s.box(HEATER).locator("header").click();
  const corner = (await s.box(HEATER).locator(".react-flow__resize-control.handle.bottom.right").boundingBox())!;
  await s.drag({ x: corner.x + corner.width / 2, y: corner.y + corner.height / 2 }, 70, 50);
  const resized = await s.places();
  expect(resized[HEATER]!.width).toBeGreaterThan(moved[HEATER]!.width + 30);
  expect(resized[HEATER]!.height).toBeGreaterThan(moved[HEATER]!.height + 20);

  await s.button("Undo").click(); await s.settled();
  expect(await s.places()).toEqual(moved);
  await s.button("Undo").click(); await s.settled();
  expect(await s.places()).toEqual(start);
  await s.button("Redo").click(); await s.settled();
  expect(await s.places()).toEqual(moved);
  await s.button("Undo").click(); await s.settled();
});

test("filters combine, show as tags, and undo", async () => {
  await heater();
  expect(await s.tags()).toEqual(["Within 1 step of Heater", "No “calls” links", "No unknown links"]);
  await s.page.getByLabel("Methods").uncheck(); await s.settled();
  expect(await s.tags()).toContain("Only classes, functions and fields");
  expect(await s.box(HEATER).locator(".member").count()).toBe(1);
  await s.page.getByLabel("Name contains").fill("relay");
  await expect.poll(() => s.boxes()).toEqual(["cpp:app::RelayHeater"]);
  await s.page.locator(".tag", { hasText: "Within 1 step" }).click(); await s.settled();
  await s.page.locator(".tag", { hasText: "Name has" }).click(); await s.settled();
  expect((await s.boxes()).length).toBe(0); // no part of the project is picked any more
  for (let i = 0; i < 4; i++) await s.page.keyboard.press("Control+z");
  await s.settled();
  expect(await s.tags()).toEqual(["Within 1 step of Heater", "No “calls” links", "No unknown links"]);
  expect(await s.box(HEATER).locator(".member").count()).toBe(4);
});

test("hiding a box can be undone", async () => {
  await heater();
  await s.box(HEATER).locator("header").click();
  await s.button("Hide").click(); await s.settled();
  expect(await s.boxes()).toEqual(["cpp:app::RelayHeater", "cpp:app::Thermostat"]);
  await s.button("Undo").click(); await s.settled();
  expect(await s.boxes()).toContain(HEATER);
});

test("clicking an item shows its source lines", async () => {
  await heater();
  await s.box(HEATER).locator(".member", { hasText: "on()" }).click();
  const source = s.page.locator(".excerpt");
  await expect.poll(() => source.count()).toBe(2);
  expect(await source.nth(0).innerText()).toContain("src/Heater.h:6");
  expect(await source.nth(0).innerText()).toContain("virtual void on();");
  expect((await source.nth(1).innerText()).replace(/\s+/g, " ")).toContain("void Heater::on() { active = true; }");
  await s.page.locator(".links .go", { hasText: "tick" }).click();
  await expect.poll(() => s.page.locator(".detail-panel h2").innerText()).toBe("tick(int)");
});

test("nothing was loaded from anywhere else, and nothing went wrong", () => {
  expect(s.requests.filter((u) => !u.startsWith(s.url) && !u.startsWith("data:") && !u.startsWith("blob:"))).toEqual([]);
  expect(s.errors).toEqual([]);
});
