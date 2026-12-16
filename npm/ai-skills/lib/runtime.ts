import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { constants } from "node:os";
import { dirname, join, resolve } from "node:path";

import { PACKAGE_ROOT } from "./paths.ts";

export const RUNTIME_TARGETS = [
  "linux-x64",
  "linux-arm64",
  "darwin-x64",
  "darwin-arm64",
  "windows-x64",
] as const;
export type RuntimeTarget = (typeof RUNTIME_TARGETS)[number];
export interface PackagedRuntime {
  interpreter: string;
  entryPoint: string;
  catalog?: string;
  version?: string;
}

/** Select only a local, self-contained payload; never search PATH or download. */
export function resolvePackagedRuntime({
  env = process.env,
  platform = process.platform,
  arch = process.arch,
}: { env?: NodeJS.ProcessEnv; platform?: string; arch?: string } = {}): PackagedRuntime | null {
  const target = `${platform === "win32" ? "windows" : platform}-${arch}`;
  if (!RUNTIME_TARGETS.some((supported) => supported === target)) {
    throw new Error(`Unsupported packaged runtime target: ${target}`);
  }
  let bundle: string;
  let catalog: string | undefined;
  let version: string | undefined;
  if (env.AI_SKILLS_RUNTIME_ROOT && existsSync(join(PACKAGE_ROOT, "tsconfig.json"))) {
    bundle = resolve(env.AI_SKILLS_RUNTIME_ROOT, target);
  } else {
    const read = (file: string): { version: string; name: string } =>
      JSON.parse(readFileSync(file, "utf8"));
    const wrapper = read(join(PACKAGE_ROOT, "package.json"));
    const locate = (name: string): string => {
      const file = createRequire(import.meta.url).resolve(name + "/package.json");
      const manifest = read(file);
      if (manifest.version !== wrapper.version || manifest.name !== name) {
        throw new Error(`Mismatched package ${name}, expected ${wrapper.version}`);
      }
      return dirname(file);
    };
    try {
      bundle = locate(`@lgtm-hq/ai-skills-${target}`);
      catalog = locate("@lgtm-hq/ai-skills-artifacts");
      version = wrapper.version;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "MODULE_NOT_FOUND") return null;
      throw error;
    }
  }
  const interpreter = join(
    bundle,
    "python",
    ...(platform === "win32" ? ["python.exe"] : ["bin", "python3"]),
  );
  const entryPoint = join(bundle, "engine", "__main__.py");
  if (!existsSync(interpreter) || !existsSync(entryPoint)) {
    throw new Error(`Packaged runtime is incomplete: ${bundle}`);
  }
  return { interpreter, entryPoint, ...(catalog ? { catalog, version } : {}) };
}

/** Forward the process contract without interpreting Python command semantics. */
export async function runPackagedRuntime(runtime: PackagedRuntime, argv: string[]): Promise<void> {
  // The engine selects packages and pins. Supply only the local crypto helper,
  // never an environment verdict or a command discovered through PATH.
  const extension = import.meta.url.endsWith(".ts") ? "ts" : "js";
  const isolated = runtime.catalog ? ["-I", "-B"] : [];
  const child = spawn(runtime.interpreter, [...isolated, runtime.entryPoint, ...argv], {
    stdio: "inherit",
    env: {
      ...process.env,
      ...(runtime.catalog
        ? {
            _AI_SKILLS_CATALOG: runtime.catalog,
            _AI_SKILLS_SOURCE: `npm:@lgtm-hq/ai-skills-artifacts@${runtime.version}`,
          }
        : {}),
      // Even runtime caches must stay untouched on a rejected install.
      PYTHONDONTWRITEBYTECODE: "1",
      BUN_RUNTIME_TRANSPILER_CACHE_PATH: "0",
      NODE_DISABLE_COMPILE_CACHE: "1",
      _AI_SKILLS_JS_RUNTIME: process.execPath,
      _AI_SKILLS_VERIFIER: fileURLToPath(
        new URL(`./verify-artifact.${extension}`, import.meta.url),
      ),
    },
  });
  const signals = ["SIGINT", "SIGTERM", "SIGHUP"] as const;
  const handlers = signals.map((signal) => {
    const forward = () => {
      child.kill(signal);
    };
    process.on(signal, forward);
    return { signal, forward };
  });
  const cleanup = () => {
    for (const { signal, forward } of handlers) {
      process.removeListener(signal, forward);
    }
  };
  let result: { code: number | null; signal: NodeJS.Signals | null };
  try {
    result = await new Promise<{ code: number | null; signal: NodeJS.Signals | null }>(
      (resolveExit, reject) => {
        child.once("error", reject);
        child.once("close", (code, signal) => resolveExit({ code, signal }));
      },
    );
  } finally {
    cleanup();
  }
  if (result.signal) {
    process.exitCode = 128 + (constants.signals[result.signal] ?? 1);
    // Only re-raise the termination signals we forward. Other signals may be
    // ignored (SIGPIPE) or activate runtime features (Node's SIGUSR1 debugger).
    if (signals.some((signal) => signal === result.signal)) {
      process.kill(process.pid, result.signal);
    }
  } else {
    process.exitCode = result.code ?? 1;
  }
}
