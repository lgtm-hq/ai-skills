#!/usr/bin/env node

import { resolvePackagedRuntime, runPackagedRuntime } from "../lib/runtime.ts";

async function main(): Promise<void> {
  const runtime = resolvePackagedRuntime();
  if (!runtime) {
    throw new Error("Missing packaged runtime. Reinstall with optional dependencies enabled.");
  }
  await runPackagedRuntime(runtime, process.argv.slice(2));
}

main().catch((error: unknown) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
