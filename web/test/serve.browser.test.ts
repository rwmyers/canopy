// A Git repo, with `canopy serve`. Only the Rust version has it.
import { execFileSync } from "node:child_process";
import { appendFileSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { afterAll, beforeAll, describe, expect, inject, test } from "vitest";
import type { Version } from "../src/api";
import { Session } from "./browser";

describe.skipIf(!process.env.CANOPY_RUST)("a repo", () => {
  let s: Session, work: string, repo: string;
  const git = (...args: string[]) => execFileSync("git", ["-C", repo, ...args], { encoding: "utf8" }).trim();
  beforeAll(async () => {
    work = mkdtempSync(join(inject("work"), "serve-")); repo = join(work, "firmware");
    execFileSync("git", ["clone", "-q", "-c", "advice.detachedHead=false", join(inject("work"), "v3", "canopy-sample-firmware"), repo]);
    git("checkout", "-q", "-B", "main", "v1");
    git("checkout", "-q", "-b", "work", "v2");
    s = await Session.repo(repo, join(work, "out"));
  });
  afterAll(async () => { await s.close(); rmSync(work, { recursive: true, force: true }); });

  const marks = () => s.page.locator(".box").evaluateAll((all) => Object.fromEntries(all.map((b) => [(b as HTMLElement).dataset.box!.replace("cpp:", ""), (b as HTMLElement).dataset.change ?? ""])));
  const chosen = (side: string) => s.page.locator(`.version[data-side=${side}] b`).innerText();
  const choose = async (side: "Older" | "Newer", query: string) => {
    await s.page.getByRole("combobox", { name: `${side} version` }).fill(query);
    await s.page.getByRole("option").first().click();
  };
  const show = async () => {
    await s.button("Show what changed").click();
    await s.page.waitForSelector(".change-list");
    await s.settled();
  };

  test("compares the branch with main, and goes back", async () => {
    await s.reset();
    await s.button("Compare").click();
    await expect.poll(() => chosen("old")).toBe("main");
    expect(await chosen("new")).toBe("The code as it is now");
    await show();
    expect(await s.page.locator(".bar h1 small").innerText()).toBe("main → now");
    expect(await marks()).toMatchObject({ "app::RelayHeater": "removed", "app::Buzzer": "added", "app::ControlTask": "changed" });
    // The source of each side comes from its own version
    await s.page.locator('.change-list .go[title="cpp:app::ControlTask::run()"]').click();
    const changed = (kind: string) => s.page.locator(`.detail-panel pre .${kind}`).allInnerTexts().then((all) => all.map((t) => t.trim()));
    await expect.poll(() => changed("removed")).toEqual(["Logger::line(error.what());"]);
    expect(await changed("added")).toEqual(["display.show(error.what());"]);
    await s.button("Same one").click();
    await expect.poll(async () => (await marks())["app::SolidStateHeater"]).toBe("changed");
    await s.page.goBack();
    await s.page.waitForSelector(".start");
    expect(await s.page.locator(".change-list").count()).toBe(0);
    expect(s.errors).toEqual([]);
  });

  test("compares any two versions", async () => {
    await s.reset();
    await s.button("Compare").click();
    await s.page.waitForSelector(".version");
    await choose("Older", "v2");
    // The menu stays open, though the chosen option is gone
    await choose("Newer", "add documentation");
    expect(await chosen("old")).toBe("v2");
    await show();
    expect([...new Set(Object.values(await marks()))]).toEqual(["doc"]);
    await s.button("Versions").click();
    await expect.poll(() => chosen("old")).toBe("v2");
    await s.button("Swap").click();
    expect(await chosen("new")).toBe("v2");
    // Something that isn't in the list
    await choose("Older", "HEAD~0");
    expect(await chosen("old")).toBe("HEAD~0");
    await show();
    expect(await s.page.locator(".start h2").innerText()).toBe("Nothing changed");
    await s.button("Versions").click();
    await s.button("Stop comparing").click();
    await s.page.waitForSelector(".chat");
    expect(new URL(s.page.url()).search).toBe("");
    expect(s.errors).toEqual([]);
  });

  test("a long branch name leaves room for the buttons", async () => {
    git("branch", "-f", "someone/a-long-name-for-a-branch-that-explains-everything", "main");
    await s.page.setViewportSize({ width: 1280, height: 800 });
    try {
      await s.page.goto(`${s.url}?old=refs/heads/someone/a-long-name-for-a-branch-that-explains-everything`);
      await s.page.waitForSelector(".change-list");
      const spots = await s.page.locator(".bar > *").evaluateAll((all) => all.map((one) => one.getBoundingClientRect()).map((r) => [r.left, r.right, r.height]));
      spots.forEach(([left, right, height], i) => { expect(left).toBeGreaterThanOrEqual(i ? spots[i - 1]![1]! : 0); expect(right).toBeLessThanOrEqual(1280); expect(height).toBeLessThan(48); });
    } finally { await s.page.setViewportSize({ width: 1500, height: 900 }); }
  });

  test("a version that isn't there says so", async () => {
    await s.page.goto(`${s.url}?old=nothing`);
    await expect.poll(() => s.page.locator("main.message").innerText()).toContain("Git knows no commit called nothing");
    await s.page.getByRole("link", { name: "Open the code as it is now" }).click();
    await s.page.waitForSelector(".app");
    expect(s.errors.splice(0)).toEqual([expect.stringContaining("400")]);
  });

  test("scans again and keeps the diagram", async () => {
    await s.reset();
    await s.pick("Class, function or folder", "Buzzer");
    await s.box("cpp:app::Buzzer").locator(".member").first().click();
    const before = await s.places();
    const header = join(repo, "src/Extra.h");
    writeFileSync(header, "#include \"Buzzer.h\"\nnamespace app { class Extra { Buzzer buzzer; }; }\n");
    try {
      await s.button("Rescan").click();
      await expect.poll(() => s.boxes()).toContain("cpp:app::Extra");
      await s.settled();
      const after = await s.places();
      expect(Object.keys(before).every((id) => id in after)).toBe(true);
      expect(await s.page.locator(".bar h1 small").innerText()).toMatch(/-dirty$/);
      await expect.poll(() => s.button("Rescan").count(), { timeout: 4000 }).toBe(1);
      // Also in a comparison
      await s.page.goto(`${s.url}?old=HEAD`);
      await s.page.waitForSelector(".change-list"); await s.settled();
      expect((await marks())["app::Extra"]).toBe("added");
      appendFileSync(header, "namespace app { class Another {}; }\n");
      await s.button("Rescan").click();
      await expect.poll(async () => (await marks())["app::Another"]).toBe("added");
    } finally { rmSync(header); }
    expect(s.errors).toEqual([]);
  });

  test("one scan without a repo has none of this", async () => {
    const other = await Session.open(join(inject("work"), "canopy-sample-firmware-v1"));
    try {
      await other.reset();
      expect(await other.button("Rescan").count() + await other.button("Compare").count()).toBe(0);
    } finally { await other.close(); }
  });
});

test("versions are found by name first, then by message", async () => {
  (globalThis as { location?: unknown }).location ??= { search: "" };
  const { versionOptions } = await import("../src/Versions");
  const one = (id: string, name: string, kind: string, note = ""): Version => ({ id, name, kind, date: "2026-12-28", note });
  const find = versionOptions([one("", "The code as it is now", ""), one("refs/heads/fix-v1", "fix-v1", "branch"), one("refs/tags/v1", "v1", "tag"),
    one("abc1234def", "abc1234", "commit", "Prepare v1"), one("abc9999def", "abc9999", "commit", "Start")]);
  const say = (query: string) => find(query).map((o) => o.text);
  expect(say("v1")).toEqual(["v1", "fix-v1", "abc1234 Prepare v1"]);
  expect(say("abc1234d")).toEqual(["abc1234 Prepare v1"]);
  expect(say("abc")).toEqual(["abc1234 Prepare v1", "abc9999 Start"]);
  expect(say("")).toHaveLength(5);
  expect(find("HEAD~3")).toEqual([{ key: "HEAD~3", text: "HEAD~3", note: "Look it up in Git" }]);
});
