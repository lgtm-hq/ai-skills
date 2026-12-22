import { lstat, readFile, readlink } from "node:fs/promises";
import { homedir } from "node:os";
import { dirname, isAbsolute, join, resolve } from "node:path";

import { nodeReadOnlyFs, nullIfAbsent, sha256, walkTree } from "../adapters/fs.ts";
import { hostIds, nativeRoute } from "../adapters/hosts.ts";
import { hostRecord } from "./legacy-host.ts";
import { defaultStoreRoot } from "../adapters/shared/skill-explode.ts";
import type { StateScope } from "../adapters/types.ts";
import { agentSkillsRoot, getLockfilePath, readLockfile, stampDelivery } from "../lockfile.ts";
import type { LockEnvironment } from "../lockfile.ts";
import { readRepoContext, trackedAtOrUnder } from "../modes/repo.ts";
import { assertRealDirectories, currentHash, linkedDirectory } from "./journal.ts";
import type { NextState } from "./journal.ts";
import { readReceipt, scopeStateDir, stateRoot } from "./receipts.ts";
import type { OwnedPath } from "./receipts.ts";
import { withStateSession } from "./recover.ts";
import type { JournalHooks, PlannedOp } from "./recover.ts";

interface Migration {
  lines: string[];
  next: NextState;
  ops: PlannedOp[];
}

const stat = (path: string) => lstat(path).catch(nullIfAbsent);

/** Refuse to create state or replay an interrupted journal through a link. */
export async function assertMigrationState(env: LockEnvironment, scope?: StateScope) {
  const state = stateRoot(env);
  const home = env.home ?? homedir();
  if (state === join(home, ".ai-skills", "state")) {
    await assertRealDirectories(home, state, "migration state");
  }
  await assertRealDirectories(state, join(state, "journal"), "migration journal");
  if (scope) {
    const { dir } = await scopeStateDir(scope, env);
    await assertRealDirectories(state, join(dir, "generations"), "migration receipt");
    const receipt = join(dir, "receipt.json");
    if ((await stat(receipt))?.isSymbolicLink())
      throw new Error(`Refusing linked receipt: ${receipt}`);
  }
}

/** Read and validate exactly the bytes we will archive. Never follow a lock link. */
async function source(scope: StateScope, env: LockEnvironment) {
  const path = getLockfilePath(scope, env);
  const base = resolve(scope === "global" ? (env.home ?? homedir()) : (env.cwd ?? process.cwd()));
  await assertRealDirectories(base, dirname(path), "migration");
  await assertMigrationState(env, scope);
  const info = await stat(path);
  if (!info || (await readReceipt(scope, env))) return null;
  if (!info.isFile()) throw new Error(`Invalid gateway lockfile: ${path}`);
  const content = await readFile(path);
  const text = content.toString("utf8");
  const lock = await readLockfile(scope, { ...env, read: async () => text });
  if (JSON.parse(text).version === 1) return null;
  if (typeof lock.gatewayVersion !== "string") throw new Error(`Invalid gateway lockfile: ${path}`);
  return { path, base, content, lock, mode: info.mode & 0o777 };
}

/** A link to the canonical skill store is the only allowed directory indirection. */
async function skillLink(base: string, root: string, skill: string, store: string) {
  const directory = await linkedDirectory(base, root, "migration");
  if (directory) return { path: directory, hash: null };
  const path = join(root, skill);
  if (!(await stat(path))?.isSymbolicLink()) return null;
  const target = await readlink(path);
  if (resolve(root, target) !== join(store, skill)) {
    return { path, hash: null };
  }
  return { path, hash: sha256(`symlink:${target}`) };
}

/** Read-only migration plan. Derive cleanup locations from trusted host layouts. */
export async function planMigration(
  scope: StateScope,
  env: LockEnvironment = {},
): Promise<Migration | null> {
  const input = await source(scope, env);
  if (!input) return null;
  const { base, content, path, lock } = input;
  const repo = scope === "project" ? await readRepoContext(base) : null;
  const tracked = (file: string) => repo && trackedAtOrUnder(repo, file).length > 0;
  const store = defaultStoreRoot(scope, env);
  for (const entry of Object.values(lock.plugins)) {
    if (
      Object.keys(entry.agents).some((host) => !hostIds().includes(host)) ||
      (entry.skills !== undefined &&
        (!Array.isArray(entry.skills) || entry.skills.some((skill) => typeof skill !== "string")))
    ) {
      throw new Error(`Invalid gateway lockfile: ${path}`);
    }
  }
  const plugins = stampDelivery(lock.plugins, scope);
  const paths: Record<string, OwnedPath> = {};
  const ops: PlannedOp[] = [];
  const lines = [`migrate\t${path}`];
  const origin = { adapter: "migration", host: "", owner: "" };
  const clean = new Map<string, Record<string, string>>([[store, {}]]);
  const linked = new Set<string>();
  const live = new Set<string>();
  const skipped = new Set<string>();
  const keepLink = (path: string) => {
    if (!skipped.has(path)) lines.push(`kept\tlinked\t${path}`);
    skipped.add(path);
  };
  const own = (file: string, hash: string, owner: string) => {
    if (paths[file] && paths[file].hash !== hash)
      throw new Error(`Conflicting hashes in ${path}: ${file}`);
    paths[file] ??= { owner, hash, previousHash: hash };
  };
  await assertRealDirectories(base, store, "migration");
  for (const [owner, entry] of Object.entries(plugins)) {
    entry.origin = `legacy:${entry.repo}@${entry.sha}`;
    for (const [host, install] of Object.entries(entry.agents)) {
      const { root, files, mode } = install;
      const native = mode === "native-plugin";
      const route = nativeRoute(host);
      const invalid = () =>
        new Error(`Invalid gateway lockfile ${path}: ${owner} on ${host} at ${root}`);
      if (root.startsWith("cli:")) {
        if (
          !native ||
          (install.hostScope === "project" && scope !== "project") ||
          route?.kind !== "cli" ||
          root !== `cli:${host}` ||
          Object.values(files).some((hash) => hash !== "")
        )
          throw invalid();
        await hostRecord(owner, host, install, env, ops);
        lines.push(`${owner}\t${host}\tnative-plugin\thost scope ${install.hostScope}`);
        continue;
      }
      if (!isAbsolute(root)) throw invalid();
      const expected = native
        ? route?.kind === "tree" && join(base, route.pluginsDir, owner)
        : agentSkillsRoot(scope, host, env);
      if (root !== expected) throw invalid();
      const directory = await linkedDirectory(base, root, "migration");
      if (directory) keepLink(directory);
      else live.add(root);
      if (native) {
        clean.set(root + ".staging", files);
        clean.set(root + ".bak", files);
      }
      let committed = false;
      for (const [name, hash] of Object.entries(files)) {
        const parts = name.split("/");
        if (
          parts.some((part) => !part || part === "." || part === ".." || /[\\:\0]/.test(part)) ||
          !/^[a-f0-9]{64}$/.test(hash) ||
          (!native && parts.length < 2)
        )
          throw invalid();
        if (directory) continue;
        const skill = parts[0]!;
        const link = native ? null : await skillLink(base, root, skill, store);
        if (link?.hash === null) {
          keepLink(link.path);
          delete files[name];
          continue;
        }
        const file = join(link ? store : root, name);
        await assertRealDirectories(base, dirname(file), "migration");
        if ((await stat(file))?.isSymbolicLink()) throw new Error(`Refusing symlink: ${file}`);
        if (link) {
          linked.add(skill);
          own(link.path, link.hash, owner);
        }
        if (!native) {
          const hashes = clean.get(store)!;
          hashes[name] = hashes[name] === undefined || hashes[name] === hash ? hash : "";
          committed ||= Boolean(tracked(link?.path ?? file));
        }
        own(file, hash, owner);
        const actual = await currentHash(file);
        if (actual !== hash)
          lines.push(`kept\t${actual === null ? "missing" : "modified"}\t${file}`);
      }
      if (directory || (!native && !Object.keys(files).length)) {
        delete entry.agents[host];
        continue;
      }
      if (mode === "repo-materialize") install.output = committed ? "committed" : "excluded";
      lines.push([owner, host, mode, install.output].filter(Boolean).join("\t"));
    }
    if (!Object.keys(entry.agents).length) delete plugins[owner];
  }

  for (const root of live) {
    for (const item of await walkTree(nodeReadOnlyFs, root)) {
      const file = join(root, item.relative);
      if (item.kind !== "dir" && !paths[file] && !skipped.has(file))
        lines.push(`kept\tunowned\t${file}`);
    }
  }
  for (const [root, hashes] of clean) {
    const directories = new Set<string>();
    await assertRealDirectories(base, root, "migration cleanup");
    for (const item of await walkTree(nodeReadOnlyFs, root)) {
      if (item.kind === "dir") continue;
      const file = join(root, item.relative);
      if (paths[file]) continue;
      const skill = item.relative.split("/")[0]!;
      const hash = hashes[item.relative];
      if (!hash || item.kind !== "file" || tracked(file)) {
        lines.push(`kept\tunowned or tracked\t${file}`);
        continue;
      }
      if (root === store) {
        for (const host of hostIds()) {
          // A linked root may hide a store consumer. Keep the candidate
          // without walking the link to find out.
          const link = await skillLink(base, agentSkillsRoot(scope, host, env), skill, store);
          if (link?.hash === null) keepLink(link.path);
          if (link) linked.add(skill);
        }
        if (linked.has(skill)) {
          lines.push(`kept\tlinked\t${file}`);
          continue;
        }
      }
      if ((await currentHash(file)) !== hash) {
        lines.push(`kept\tmodified\t${file}`);
        continue;
      }
      // Only try to prune parents of verified removals. rmdir cannot
      // consume an unowned child or a directory repopulated after planning.
      for (let dir = dirname(file); dir !== root; dir = dirname(dir)) directories.add(dir);
      if (root !== store) directories.add(root);
      lines.push(`remove\t${file}`);
      ops.push({
        base,
        roots: [root],
        origin,
        op: { kind: "remove-owned", path: file, expectHash: hash },
      });
    }
    for (const path of [...directories].sort((a, b) => b.length - a.length)) {
      ops.push({ base, roots: [root], origin, op: { kind: "rmdir", path } });
    }
  }
  const doctor = join(env.home ?? homedir(), ".ai-skills", "doctor.json");
  if (await stat(doctor)) lines.push(`kept\tunowned\t${doctor}`);
  if (tracked(path)) {
    lines.push(`kept\ttracked\t${path}`);
  } else {
    const backup = path + ".v2.migrated";
    if ((await stat(backup)) || tracked(backup)) throw new Error(`Refusing to overwrite ${backup}`);
    const hash = sha256(content);
    lines.push(`archive\t${backup}`);
    ops.push(
      {
        base,
        roots: [backup],
        origin,
        op: {
          kind: "write-file",
          path: backup,
          content,
          hash,
          expectHash: null,
          mode: input.mode,
        },
      },
      {
        base,
        roots: [path],
        origin,
        op: { kind: "remove-owned", path, expectHash: hash },
      },
    );
  }
  return {
    lines,
    ops,
    next: {
      plugins,
      importedPaths: paths,
      legacyLockHash: sha256(content),
      artifactDigest: null,
      fingerprints: { adapters: {}, policy: null },
    },
  };
}

/** Re-plan under the machine lock after recovering any interrupted generation. */
export async function migrateV2(
  scope: StateScope,
  env: LockEnvironment = {},
  hooks?: JournalHooks,
) {
  await assertMigrationState(env, scope);
  return withStateSession({ scope, env }, async (session) => {
    const plan = await planMigration(scope, env);
    if (!plan) return null;
    await session.transact({ kind: "migrate", ops: plan.ops, next: plan.next, hooks });
    return plan.lines;
  });
}
