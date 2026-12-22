#!/usr/bin/env node

import { handleMigration } from "../lib/migration.ts";
import { resolvePackagedRuntime, runPackagedRuntime } from "../lib/runtime.ts";

async function main(): Promise<void> {
  const runtime = resolvePackagedRuntime();
  if (!runtime) {
    throw new Error("Missing packaged runtime. Reinstall with optional dependencies enabled.");
  }
  const argv = process.argv.slice(2);
  const run = (args: string[]) => runPackagedRuntime(runtime, args);
  if (!(await handleMigration(argv, run))) await run(argv);
}

main().catch((error: unknown) => {
  console.error(error instanceof Error ? error.message : String(error));
  process.exitCode = 1;
});
