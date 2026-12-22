/** Config operations share the packaged engine's lossless editor and payload checks. */
import { execFileSync } from "node:child_process";
import { basename, dirname, join, relative, resolve, sep } from "node:path";
import { CHECKOUT_ROOT } from "../paths.ts";
import { resolvePackagedRuntime } from "../runtime.ts";
import { evaluateTrust } from "../trust/evaluate.ts";
import { assertRealDirectories } from "../journal/journal.ts";
import { excludePattern } from "../modes/git-exclude.ts";
import { materializeOps } from "../modes/files.ts";
import { nodeReadOnlyFs, nullIfAbsent, sha256, walkTree } from "./fs.ts";
import type {
  KeptItem,
  Op,
  PlanInput,
  ReadOnlyFs,
  Role,
  SupportReport,
  SupportRequest,
} from "./types.ts";

export const CONFIG_ROLES = ["integration", "lifecycle"] as const;
type ConfigRole = (typeof CONFIG_ROLES)[number];
export function isConfig(role: Role): role is ConfigRole {
  return role === "integration" || role === "lifecycle";
}
export interface Claim {
  file: string;
  path: string[];
  host: string;
  owner: string;
  package: string;
  hash: string;
  previousHash: string | null;
  created: string[];
}
export interface ConfigUndo {
  keys: { path: string[]; before: unknown; position?: number | null; after: string | null }[];
  created: string[];
  beforeMode: number;
}
export interface Edit {
  config: ConfigUndo;
  claims: Claim[];
  notes: string[];
  text: string | null;
}
type Context = Pick<SupportRequest, "host" | "mode" | "scope" | "role">;

export function destination({ host, mode, scope, role }: Context): string | null {
  if (!isConfig(role)) return null;
  const hook = role === "lifecycle";
  if (host === "codex") return !hook && mode === "user-explode" ? ".codex/config.toml" : null;
  if (host !== "cursor" && host !== "claude-code") return null;
  if (mode === "native-plugin") {
    if (host === "cursor" && scope === "project") return null;
    return hook ? "hooks/hooks.json" : host === "cursor" ? "mcp.json" : ".mcp.json";
  }
  if (host === "cursor") return hook ? ".cursor/hooks.json" : ".cursor/mcp.json";
  return hook ? ".claude/settings.json" : scope === "project" ? ".mcp.json" : ".claude.json";
}

export function configSupport(request: Context, base: SupportReport): SupportReport {
  if (!isConfig(request.role) || base.route === "unavailable") return base;
  if (!destination(request))
    return {
      ...base,
      state: "platform-unavailable",
      route: "unavailable",
      reason: request.role + " has no projection on this route",
    };
  return {
    ...base,
    state: "unverified",
    reason: "The executable route is not qualified in docs/parity/matrix.yaml",
  };
}

function engine(data: object): Edit {
  try {
    return runEngine(data);
  } catch (error) {
    if (
      (error as NodeJS.ErrnoException).code === "ENOENT" ||
      (error instanceof Error && error.message.startsWith("Packaged runtime is incomplete"))
    ) {
      throw new Error(
        "The config engine is missing. Run `uv sync` in the checkout or reinstall ai-skills, then retry. Keep any pending journal for recovery.",
        { cause: error },
      );
    }
    throw error;
  }
}

function runEngine(data: object): Edit {
  // The checkout uses its pinned uv environment. Packaged adapters can only
  // use the adjacent engine. Neither PATH nor the working directory is trusted.
  const runtime = resolvePackagedRuntime({ env: {} });
  const python =
    runtime?.interpreter ??
    join(
      CHECKOUT_ROOT,
      ".venv",
      process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
    );
  const library = runtime ? join(dirname(runtime.entryPoint), "lib") : join(CHECKOUT_ROOT, "src");
  const raw = execFileSync(
    python,
    [
      "-I",
      "-B",
      "-c",
      "import sys,runpy; sys.path.insert(0,sys.argv[1]); runpy.run_module('ai_skills_engine.install.config_plan',run_name='__main__')",
      library,
    ],
    { input: JSON.stringify(data), encoding: "utf8", maxBuffer: 32 * 1024 * 1024 },
  );
  const result = JSON.parse(raw) as Edit & { error?: string };
  if (result.error) throw new Error(result.error);
  return result;
}

export async function configImage(fs: ReadOnlyFs, base: string, file: string) {
  await assertRealDirectories(base, dirname(file), "config", undefined, (path) =>
    fs.lstat(path).catch(nullIfAbsent),
  );
  const stat = await fs.lstat(file).catch(nullIfAbsent);
  if (stat && !stat.isFile()) throw new Error("unsafe config: " + file);
  const bytes = stat ? await fs.readFile(file) : null;
  return {
    original: bytes ? Buffer.from(bytes).toString("base64") : null,
    expectHash: bytes ? sha256(bytes) : null,
    mode: stat?.mode === undefined ? 0o600 : stat.mode & 0o777,
  };
}

export function retireConfig(
  file: string,
  original: string | null,
  claims: Claim[],
  retire: string[],
  mode: number,
): Edit {
  return engine({
    file,
    original,
    mode,
    claims,
    retire,
    package: "",
    host: claims[0]!.host,
    rules: [],
    items: [],
  });
}

/** The engine also returns the inverse of an inverse, so rollback is journaled safely. */
export function configMutation(file: string, expectHash: string | null, edit: Edit) {
  const { config, text } = edit;
  if (!config.keys.length) return null;
  if (text === null) {
    return expectHash === null
      ? null
      : { kind: "remove-owned" as const, path: file, expectHash, config };
  }
  const content = Buffer.from(text);
  return {
    kind: "write-file" as const,
    path: file,
    expectHash,
    config,
    content,
    hash: sha256(content),
    mode: config.beforeMode,
    shared: true as const,
    confined: true as const,
  };
}

export async function undoConfig(
  file: string,
  base: string,
  undo: ConfigUndo,
  partial: boolean,
  simulated?: Uint8Array | null,
) {
  const image = await configImage(nodeReadOnlyFs, base, file);
  const original =
    simulated === undefined
      ? image.original
      : simulated === null
        ? null
        : Buffer.from(simulated).toString("base64");
  const expectHash =
    simulated === undefined ? image.expectHash : simulated === null ? null : sha256(simulated);
  const edit = engine({
    file,
    original,
    undo,
    partial,
    claims: [],
    mode: original === null ? undo.beforeMode : image.mode,
  });
  return {
    op: configMutation(file, expectHash, edit),
    notes: edit.notes,
  };
}

async function payload(input: PlanInput, item: KeptItem, root: string) {
  const policy = input.options?.policy;
  if (!policy || !item.index) throw new Error("policy-blocked: trust-missing");
  const decisions = evaluateTrust(item.index, policy);
  const id = item.id.includes(":")
    ? item.id
    : `${input.kept.publisher}/${input.kept.pluginId}:${item.role}/${item.id}`;
  const records = (
    item.index as { packages: { capabilities: { id: string; role: string }[] }[] }
  ).packages
    .flatMap((pkg) => pkg.capabilities)
    .filter((rec) => rec.id === id && rec.role === item.role);
  if (
    records.length !== 1 ||
    !decisions.some((result) => result.id === id && result.state === "granted")
  )
    throw new Error("policy-blocked: " + id);
  const stat = await input.fs.lstat(item.source);
  if (!stat.isDirectory() && !stat.isFile()) throw new Error("unsafe capability root");
  const files: [string, string, number][] = [];
  const entries = stat.isDirectory()
    ? await walkTree(input.fs, item.source)
    : [{ kind: "file", relative: basename(item.source), mode: stat.mode }];
  for (const entry of entries) {
    if (entry.kind === "dir") continue;
    if (entry.kind !== "file" || entry.relative.includes("\\"))
      throw new Error("unsafe capability file");
    const source = stat.isDirectory() ? join(item.source, entry.relative) : item.source;
    files.push([
      entry.relative,
      Buffer.from(await input.fs.readFile(source)).toString("base64"),
      (entry.mode ?? 0) & 0o100 ? 0o755 : 0o644,
    ]);
  }
  return { files, record: records[0]!, root: join(root, sha256(id)) };
}

export async function configOps(input: PlanInput, base: string) {
  const target = destination(input);
  if (!target) throw new Error("platform-unavailable: " + input.role);
  const file = join(base, target);
  const native = input.mode === "native-plugin";
  const root = join(
    base,
    native ? "payloads" : ".ai-skills/executables",
    input.host,
    input.role,
    sha256(input.kept.pluginId),
  );
  const items = await Promise.all(
    (input.kept.items ?? [])
      .filter((item) => item.role === input.role)
      .map((item) => payload(input, item, root)),
  );
  const claims = (input.options?.claims ?? []).filter((c) => c.file === file);
  const image = await configImage(input.fs, base, file);
  const result = engine({
    file,
    original: image.original,
    mode: image.mode,
    claims,
    items,
    package: input.kept.pluginId,
    host: input.host,
    rules: input.options?.configRules ?? [],
    retire: [input.kept.pluginId],
  });
  const ops: Op[] = [];
  const written = new Set<string>();
  for (const item of items) {
    if (!result.claims.some((c) => c.owner === item.record.id)) continue;
    for (const [name, data, mode] of item.files) {
      const path = resolve(item.root, name);
      if (!path.startsWith(item.root + sep)) throw new Error("unsafe payload path");
      const existing = await configImage(input.fs, base, path);
      if (
        existing.expectHash !== null &&
        (input.options?.ownerOf?.[path] !== input.kept.pluginId ||
          input.options?.ownedHashes?.[path] !== existing.expectHash)
      )
        throw new Error(
          `unowned or edited payload: ${path}. Move this file aside before reinstalling to keep your edits.`,
        );
      const content = Buffer.from(data, "base64");
      written.add(path);
      ops.push(
        { kind: "mkdir", path: dirname(path) },
        {
          kind: "write-file",
          path,
          mode,
          content,
          hash: sha256(content),
          expectHash: existing.expectHash,
        },
      );
    }
  }
  for (const [path, hash] of Object.entries(input.options?.ownedHashes ?? {})) {
    if (
      path.startsWith(root + sep) &&
      !written.has(path) &&
      input.options?.ownerOf?.[path] === input.kept.pluginId
    ) {
      ops.push({ kind: "remove-owned", path, expectHash: hash });
    }
  }
  const mutation = configMutation(file, image.expectHash, result);
  if (mutation) {
    if (mutation.kind === "write-file" && dirname(file) !== base)
      ops.push({ kind: "mkdir", path: dirname(file) });
    ops.push(mutation);
  }
  const roots = [root, dirname(file) === base ? file : dirname(file)];
  const materialize = await materializeOps(input, ops, roots);
  if (materialize?.repo?.output === "excluded" && image.original === null && result.text !== null) {
    const path = relative(materialize.repo.top, file).split(sep).join("/");
    materialize.excludes.push(excludePattern(path, false));
  }
  return {
    ops,
    roots,
    base,
    notes: result.notes,
    configs: [{ file, claims: result.claims }],
    ...(materialize ? { materialize } : {}),
  };
}
