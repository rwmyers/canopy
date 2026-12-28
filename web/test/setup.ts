import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import type { TestProject } from "vitest/node";

const root = resolve(import.meta.dirname, "../..");

declare module "vitest" {
  export interface ProvidedContext { work: string; canopy: string }
}

/** Clones the samples at each tag and scans them, so the tests run on real graphs. */
export default function setup(project: TestProject) {
  const work = mkdtempSync(join(tmpdir(), "canopy-web-"));
  // CANOPY_RUST is the Rust version of the program
  const canopy = process.env.CANOPY_RUST ? resolve(process.env.CANOPY_RUST) : join(root, ".venv/bin/canopy");
  for (const name of ["canopy-sample-firmware", "canopy-sample-sensor", "canopy-sample-notes"]) {
    // Only the firmware has a v3, with documentation comments
    for (const tag of name === "canopy-sample-firmware" ? ["v1", "v2", "v3"] : ["v1", "v2"]) {
      const code = join(work, tag, name);
      execFileSync("git", ["clone", "-q", "-c", "advice.detachedHead=false", "--branch", tag, resolve(root, "..", name), code]);
      execFileSync(canopy, ["scan", code, "--out", join(work, `${name}-${tag}`)]);
    }
  }
  const open = process.env.CANOPY_PUBLIC;
  if (open && existsSync(open)) {
    execFileSync(canopy, ["scan", join(open, "InfiniTime"), "--out", join(work, "InfiniTime"),
      "--ignore", "src/libs", "--ignore", "src/FreeRTOS"]);
  }
  project.provide("work", work);
  project.provide("canopy", canopy);
  return () => rmSync(work, { recursive: true, force: true });
}
