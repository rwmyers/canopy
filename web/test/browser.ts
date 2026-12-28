import { spawn, type ChildProcess } from "node:child_process";
import { chromium, type Browser, type Page } from "playwright-core";
import { inject } from "vitest";

/** Starts canopy on a free port. */
export async function start(args: string[], env: Record<string, string> = {}) {
  const server = spawn(inject("canopy"), [...args, "--port", "0"], { env: { ...process.env, ...env } });
  const errors: string[] = [];
  server.stderr!.on("data", (d) => errors.push(`server: ${d}`));
  const url = await new Promise<string>((done, fail) => {
    server.stdout!.on("data", (d) => { const m = /http\S+/.exec(String(d)); if (m) done(m[0]); });
    server.on("exit", () => fail(new Error(`canopy ${args[0]} stopped: ${errors.join("")}`)));
  });
  return { server, url, errors };
}

/** Opens a target in Chrome. Keeps every request and every error, so tests can check them. */
export class Session {
  private constructor(
    readonly page: Page, readonly url: string, readonly requests: string[], readonly errors: string[],
    private browser: Browser, private server: ChildProcess,
  ) {}

  static async open(target: string, args: string[] = [], env: Record<string, string> = {}): Promise<Session> {
    return Session.serve(["open", target, ...args], env);
  }

  /** Two scans compared. */
  static diff(old: string, now: string): Promise<Session> { return Session.serve(["diff", old, now]); }

  /** A Git repo. */
  static repo(repo: string, out: string): Promise<Session> { return Session.serve(["serve", repo, "--out", out]); }

  private static async serve(args: string[], env: Record<string, string> = {}): Promise<Session> {
    const { server, url, errors } = await start(args, env);
    const requests: string[] = [];
    const browser = await chromium.launch({ executablePath: process.env.CHROME ?? "/usr/bin/google-chrome" });
    const page = await browser.newPage({ viewport: { width: 1500, height: 900 }, reducedMotion: "reduce" });
    page.setDefaultTimeout(4000);
    page.on("request", (r) => requests.push(r.url()));
    page.on("console", (m) => { if (["error", "warning"].includes(m.type())) errors.push(m.text()); });
    page.on("pageerror", (e) => errors.push(e.message));
    await page.goto(url);
    return new Session(page, url, requests, errors, browser, server);
  }

  /** Back to how the page opens. */
  async reset() {
    await this.page.goto(this.url);
    await this.page.waitForSelector(".app");
  }

  async close() {
    await this.browser.close();
    this.server.kill();
  }

  /** Pick something in one of the boxes that list matches while you type. */
  async pick(label: string, query: string) {
    await this.page.getByRole("combobox", { name: label, exact: true }).fill(query);
    await this.page.getByRole("option").first().click();
    await this.settled();
  }

  /** Waits until boxes are drawn and have stopped moving. */
  async settled() {
    let last = "";
    for (let same = 0, tries = 0; same < 3 && tries < 80; tries++) {
      await this.page.waitForTimeout(60);
      const now = JSON.stringify(await this.places());
      same = now === last ? same + 1 : 0;
      last = now;
    }
  }

  /** Box id -> its place in the diagram, whatever the zoom. */
  async places(): Promise<Record<string, { x: number; y: number; width: number; height: number }>> {
    return this.page.evaluate(() => Object.fromEntries([...document.querySelectorAll<HTMLElement>(".react-flow__node")].map((n) => {
      const at = /translate\(([-\d.]+)px, ?([-\d.]+)px\)/.exec(n.style.transform)!;
      return [n.dataset.id!, { x: +at[1]!, y: +at[2]!, width: n.offsetWidth, height: n.offsetHeight }];
    })));
  }

  async boxes(): Promise<string[]> { return Object.keys(await this.places()).sort(); }

  box(id: string) { return this.page.locator(`.react-flow__node[data-id="${id}"]`); }

  tags(): Promise<string[]> { return this.page.locator(".tag").allInnerTexts().then((t) => t.map((x) => x.replace(/\s*×$/, ""))); }

  async drag(from: { x: number; y: number }, dx: number, dy: number) {
    await this.page.mouse.move(from.x, from.y);
    await this.page.mouse.down();
    await this.page.mouse.move(from.x + dx / 2, from.y + dy / 2, { steps: 4 });
    await this.page.mouse.move(from.x + dx, from.y + dy, { steps: 4 });
    await this.page.mouse.up();
    await this.settled();
  }

  button(name: string) { return this.page.getByRole("button", { name, exact: true }); }
}
