import { undoConfig } from "../adapters/config.ts";
import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { dirname, join, sep } from "node:path";

import { resolveEnvelope } from "../adapters/envelope.ts";
import { jsonBytes, nodeReadOnlyFs, sha256 } from "../adapters/fs.ts";
import { recordedMarketplace } from "../adapters/hosts.ts";
import {
  otherScopeHoldsCliRegistration,
  registeredHostScope,
} from "../adapters/shared/cli-registrations.ts";
import { parseCliRegistration } from "../adapters/shared/native-cli.ts";
import type { StateScope as Scope } from "../adapters/types.ts";
import type { LockEnvironment } from "../lockfile.ts";
import {
  blockHash,
  findMarkerBlock,
  removeMarkerBlock,
  upsertMarkerBlock,
} from "../modes/marker-block.ts";
import { guardTrackedRemovals, readRepoContext } from "../modes/repo.ts";
import type { GitRunner } from "../modes/repo.ts";
import { currentHash, JournalTxn, preHash, resultHash } from "./journal.ts";
import type { ApplyHooks, JournalOp, Preimage } from "./journal.ts";
import { readReceipt, scopeStateDir } from "./receipts.ts";
import type { Receipt } from "./receipts.ts";
import { restoreReceipt, withStateSession } from "./recover.ts";
import type { JournalHooks, PlannedOp } from "./recover.ts";

/** Options for `rollbackGeneration`. */
export interface RollbackOptions {
  scope: Scope;
  env?: LockEnvironment;
  /** Print the compensating plan only: no lock, no recovery, no writes. */
  dryRun?: boolean;
  keepGenerations?: number | null;
  exec?: ApplyHooks["exec"];
  journal?: JournalHooks;
  report?: (line: string) => void;
  /** Reads the project's repository for the tracked-file guard; injectable for tests. */
  git?: GitRunner;
}

/** What a rollback did (or, for a dry run, would do). */
export interface RollbackResult {
  /** Generation undone. */
  from: number;
  /** Generation now current. */
  to: number;
  ops: PlannedOp[];
  /** Paths left as they are because they changed since the generation was applied. */
  kept: string[];
  /** Host effects the rollback cannot undo. */
  remaining: string[];
  /** Deterministic report (the dry-run output). */
  text: string;
  /**
   * What the restored receipt keeps as installed because another scope still
   * records it: the held plugins' records, owned paths (with the hashes left
   * on disk) and the registrations that serve them (#584).
   */
  retained: Retained;
}

/** Receipt state a rollback keeps for held plugins. */
interface Retained {
  paths: Receipt["paths"];
  records: Array<{
    pluginId: string;
    agent: string;
    entry: Receipt["plugins"][string];
  }>;
  registrations: Receipt["registrations"];
}

/**
 * The restored receipt, reconciled with what the rollback keeps: a held
 * plugin's record, owned paths and registrations stay exactly as they are,
 * so the receipt describes the files and host state left in place.
 */
function reconcileRestore(restore: Receipt, retained: Retained): Receipt {
  const plugins = { ...restore.plugins };
  for (const { agent, entry, pluginId } of retained.records) {
    const base = plugins[pluginId];
    plugins[pluginId] = base
      ? { ...base, agents: { ...base.agents, [agent]: entry.agents[agent]! } }
      : { ...entry, agents: { [agent]: entry.agents[agent]! } };
  }
  const registrations = [...restore.registrations];
  for (const registration of retained.registrations) {
    if (!registrations.some((known) => sameArgv(known.argv, registration.argv))) {
      registrations.push(registration);
    }
  }
  return {
    ...restore,
    paths: { ...restore.paths, ...retained.paths },
    plugins,
    registrations,
  };
}

/**
 * Restore the previous generation of a scope (`sk rollback`).
 *
 * The compensating plan is computed from the current generation's journal:
 * files it wrote are restored from their preimages byte for byte (or removed
 * when they were new), paths it removed are put back, and host registrations
 * it created are unregistered. A path edited since the update, or one the
 * generation does not own, is kept and reported. The plan runs as its own
 * journaled transaction, so an interrupted rollback converges too.
 *
 * @throws {Error} When the scope has no generation to roll back, or its
 *   preimages were pruned (`--keep-generations`).
 */
export async function rollbackGeneration(options: RollbackOptions): Promise<RollbackResult> {
  const env = options.env ?? {};
  if (options.dryRun) {
    const receipt = await readReceipt(options.scope, env);
    const result = await planRollback(options.scope, env, receipt);
    await guardRollbackPaths(options, receipt, result.ops);
    return result;
  }
  return withStateSession(
    {
      env,
      hooks: options.exec ? { exec: options.exec } : {},
      scope: options.scope,
      ...(options.report ? { report: options.report } : {}),
      ...(options.journal?.lockWaitMs === undefined
        ? {}
        : { lockWaitMs: options.journal.lockWaitMs }),
    },
    async (session) => {
      const result = await planRollback(options.scope, env, session.receipt);
      await guardRollbackPaths(options, session.receipt, result.ops);
      const generation = await loadGeneration(session.scopeDir, session.receipt!);
      const restore = reconcileRestore(
        restoreReceipt(await generation.baseState(), {
          root: session.root,
          scope: session.scope,
        }),
        result.retained,
      );
      await session.transact({
        hooks: options.journal,
        keepGenerations: options.keepGenerations,
        kind: "rollback",
        next: {
          artifactDigest: restore.artifactDigest,
          fingerprints: restore.fingerprints,
          plugins: restore.plugins,
          restore,
          ...(generation.intent.kind === "migrate" ? { restoreLegacy: true } : {}),
        },
        ops: result.ops,
        rollbackOf: result.from,
      });
      return result;
    },
  );
}

/**
 * Compensating plan for the scope's current generation.
 *
 * @throws {Error} When there is nothing to roll back.
 */
async function planRollback(
  scope: Scope,
  env: LockEnvironment,
  receipt: Receipt | null,
): Promise<RollbackResult> {
  if (!receipt || receipt.generation === 0) {
    throw new Error(`Nothing to roll back: no ${scope} generation has been committed`);
  }
  const { dir } = await scopeStateDir(scope, env);
  const txn = await loadGeneration(dir, receipt);
  const ops: PlannedOp[] = [];
  const kept: string[] = [];
  // Shared-file bytes as the inverses planned so far leave them, so a later
  // inverse on the same path builds on them without decoding exact-byte restores.
  const contents = new Map<string, Uint8Array | null>();
  const remaining: string[] = [];
  const simulated = new Map<string, string | null>();
  const occupied = new Set<string>();
  const label = `generation ${receipt.generation}`;
  const state = async (path: string) =>
    simulated.has(path) ? simulated.get(path)! : currentHash(path);
  const keep = (path: string, why: string) => {
    kept.push(`${path} (${why})`);
    for (let parent = dirname(path); parent !== dirname(parent); parent = dirname(parent)) {
      occupied.add(parent);
    }
  };
  const removeCreated = (missing: string[] | undefined, origin: PlannedOp) => {
    for (const created of [...(missing ?? [])].reverse()) {
      if (occupied.has(created)) {
        return;
      }
      // Confined to exactly the directory the generation recorded creating.
      ops.push({ ...origin, op: { kind: "rmdir", path: created }, roots: [created] });
      simulated.set(created, null);
    }
  };
  // A plugin registration this generation installed (or found already
  // installed) that another scope still records is kept (#584), checked
  // whether or not this generation created it. So is exactly what serves
  // it: that plugin's directory in the user envelope and its entry in the
  // envelope's marketplace index. Every other plugin rolls back as usual.
  const held = new Set<number>();
  const heldDirs: string[] = [];
  const heldEntries = new Map<string, Set<string>>();
  const retained: Retained = { paths: {}, records: [], registrations: [] };
  // Registrations the restored generation still records stay registered.
  const base = await txn.baseState();
  const basePlugins = base.receipt?.plugins ?? base.plugins;
  const baseHolds = (argv: readonly string[]) => {
    const registration = parseCliRegistration(argv);
    const install = registration
      ? basePlugins[registration.pluginId]?.agents?.[registration.agent]
      : undefined;
    return Boolean(
      registration &&
      install?.root === `cli:${registration.agent}` &&
      recordedMarketplace(install) === registration.marketplace &&
      registeredHostScope(registration.agent, install) === registration.hostScope,
    );
  };
  for (const index of txn.begunIndices()) {
    const { item, progress } = txn.opAt(index);
    const op = item.op;
    if (op.kind !== "host-exec" || !progress?.done || op.tolerateAlreadyAbsent) {
      continue;
    }
    const registration = parseCliRegistration(op.argv);
    if (
      !registration ||
      op.argv[2] !== "install" ||
      !(await otherScopeHoldsCliRegistration({
        ...registration,
        lockEnvironment: env,
        scope,
      }))
    ) {
      continue;
    }
    held.add(index);
    const { root: envelope } = await resolveEnvelope(nodeReadOnlyFs, registration.agent, "user", {
      home: env.home ?? homedir(),
    });
    const pluginDir = join(envelope, registration.pluginId);
    heldDirs.push(pluginDir);
    // The receipt keeps the held plugin as it is now: its record, the paths
    // it owns in its directory and the registration this generation made.
    const current = receipt.plugins[registration.pluginId];
    if (current?.agents?.[registration.agent]) {
      retained.records.push({
        agent: registration.agent,
        entry: current,
        pluginId: registration.pluginId,
      });
      kept.push(
        `${registration.pluginId} on ${registration.agent} stays installed (another scope ` +
          "still records its registration)",
      );
    }
    for (const [path, owned] of Object.entries(receipt.paths)) {
      if (path === pluginDir || path.startsWith(`${pluginDir}${sep}`)) {
        retained.paths[path] = owned;
      }
    }
    retained.registrations.push(
      ...receipt.registrations.filter((known) => sameArgv(known.argv, op.argv)),
    );
    const indexPath = join(envelope, ".claude-plugin", "marketplace.json");
    heldEntries.set(
      indexPath,
      (heldEntries.get(indexPath) ?? new Set<string>()).add(registration.pluginId),
    );
  }
  const servesHeld = (path: string) =>
    heldDirs.some((dir) => path === dir || path.startsWith(`${dir}${sep}`));
  const occupy = (path: string) => {
    for (let parent = dirname(path); parent !== dirname(parent); parent = dirname(parent)) {
      occupied.add(parent);
    }
  };
  for (const index of txn.begunIndices().reverse()) {
    const { item, progress } = txn.opAt(index);
    if (!progress?.done || !progress.begin) {
      continue;
    }
    const op = item.op;
    const begin = progress.begin;
    if (
      item.origin.adapter === "legacy-cli" &&
      (await otherScopeHoldsCliRegistration({
        agent: item.origin.host,
        pluginId: item.origin.owner,
        hostScope: "user",
        scope,
        lockEnvironment: env,
      }))
    )
      continue;
    if (op.kind !== "host-exec" && op.kind !== "rmdir" && servesHeld(op.path)) {
      // Removing or restoring it would break the registration that is kept.
      keep(op.path, "serves a host registration another scope still records");
      continue;
    }
    const base: PlannedOp = {
      op: { kind: "rmdir", path: "" },
      origin: item.origin,
      roots: item.roots,
      // Inverse ops stay confined to the project exactly like the forward ones.
      ...(item.base === undefined ? {} : { base: item.base }),
    };
    const push = (next: JournalOp) => ops.push({ ...base, op: next });
    if ((op.kind === "write-file" || op.kind === "remove-owned") && op.config) {
      const { op: inverse, notes } = await undoConfig(
        op.path,
        item.base ?? dirname(op.path),
        op.config,
        false,
        contents.get(op.path),
      );
      for (const note of notes) keep(op.path, note);
      if (inverse) {
        push(inverse);
        simulated.set(op.path, resultHash(inverse));
        contents.set(op.path, inverse.kind === "write-file" ? inverse.content : null);
        if (inverse.kind === "write-file") occupy(op.path);
        else removeCreated(begin.missing, base);
      }
      continue;
    }
    if (op.kind === "write-file" && heldEntries.has(op.path)) {
      // The index goes back to its earlier entries, except the held plugins'
      // entries, which stay as this generation wrote them.
      if ((await state(op.path)) !== resultHash(op)) {
        keep(op.path, `edited locally since ${label}`);
        continue;
      }
      const pre = begin.pre ?? { kind: "absent" };
      const decode = async (kind: "pre" | "post", hash: string) =>
        JSON.parse(new TextDecoder().decode(await txn.readObject(kind, hash))) as {
          plugins?: Array<{ name?: unknown }>;
        };
      const after = await decode("post", op.hash);
      const before = pre.kind === "file" ? await decode("pre", pre.hash) : null;
      const names = heldEntries.get(op.path)!;
      const plugins = [
        ...(Array.isArray(before?.plugins) ? before.plugins : []).filter(
          (entry) => !names.has(String(entry?.name)),
        ),
        ...(Array.isArray(after.plugins) ? after.plugins : []).filter((entry) =>
          names.has(String(entry?.name)),
        ),
      ].sort((left, right) => String(left.name).localeCompare(String(right.name)));
      const content = jsonBytes({ ...(before ?? after), plugins });
      const hash = sha256(content);
      push({
        content,
        hash,
        kind: "write-file",
        mode: pre.kind === "file" ? pre.mode : 0o644,
        path: op.path,
      });
      simulated.set(op.path, hash);
      occupy(op.path);
      // The restored receipt owns the merged index it now holds.
      const owned = receipt.paths[op.path];
      retained.paths[op.path] = {
        hash,
        owner: owned?.owner ?? item.origin.owner,
        previousHash: owned?.previousHash ?? null,
      };
      continue;
    }
    /** Ops that put a preimage back at `path` (a tree around kept content). */
    const restore = async (pre: Exclude<Preimage, { kind: "absent" }>, path: string) => {
      if (pre.kind === "file") {
        const content = await txn.readObject("pre", pre.hash);
        push({
          content,
          hash: pre.hash,
          kind: "write-file",
          mode: pre.mode,
          path,
          expectHash: null,
        });
      } else if (pre.kind === "symlink") {
        push({ kind: "symlink", path: path, target: pre.target });
      } else {
        const manifest = await txn.readManifest(pre.manifest);
        push({ kind: "mkdir", path: path });
        for (const entry of manifest.entries) {
          const entryPath = join(path, entry.relative);
          if (entry.kind === "dir") {
            push({ kind: "mkdir", path: entryPath });
            continue;
          }
          // Under a merge, a path still holding kept content is left alone.
          if ((await state(entryPath)) !== null) {
            continue;
          }
          if (entry.kind === "symlink") {
            push({ kind: "symlink", path: entryPath, target: entry.target! });
          } else {
            const content = await txn.readObject("pre", entry.hash!);
            push({
              content,
              hash: entry.hash!,
              kind: "write-file",
              mode: entry.mode ?? 0o644,
              path: entryPath,
            });
          }
        }
      }
    };
    switch (op.kind) {
      case "write-file":
      case "symlink": {
        const pre = begin.pre ?? { kind: "absent" };
        const current = await state(op.path);
        if (
          op.kind === "write-file" &&
          op.shared &&
          current !== null &&
          current !== resultHash(op) &&
          current !== preHash(pre)
        ) {
          // A shared file edited around its managed blocks: the blocks this
          // generation wrote are undone by key and hash, every other byte stays.
          const undone = await undoMarkerBlocks(
            txn,
            op,
            pre,
            current,
            label,
            keep,
            contents.get(op.path),
          );
          if (undone !== null) {
            push(undone);
            simulated.set(op.path, undone.kind === "write-file" ? undone.hash : null);
            contents.set(op.path, undone.kind === "write-file" ? undone.content : null);
          }
          removeCreated(begin.missing, base);
          break;
        }
        if (current === resultHash(op)) {
          if (pre.kind === "file") {
            const content = await txn.readObject("pre", pre.hash);
            if (op.kind === "write-file" && op.shared) {
              contents.set(op.path, content);
            }
            push({
              content,
              hash: pre.hash,
              kind: "write-file",
              mode: pre.mode,
              path: op.path,
              // A shared file (marker blocks, excludes) stays shared on the way
              // back: never owned, hash-checked, and confined like the forward write.
              ...(op.kind === "write-file" && op.shared
                ? {
                    expectHash: current,
                    shared: true as const,
                    ...(op.confined ? { confined: true as const } : {}),
                  }
                : {}),
            });
          } else {
            if (op.kind === "write-file" && op.shared) {
              contents.set(op.path, null);
            }
            push({ expectHash: current!, kind: "remove-owned", path: op.path });
            // Executor ops replace only files or absent paths today; restore
            // any other preimage kind the same way a removal is restored.
            if (pre.kind !== "absent") {
              await restore(pre, op.path);
            }
          }
          simulated.set(op.path, preHash(pre));
        } else if (current !== preHash(pre) && current !== null) {
          keep(op.path, `edited locally since ${label}`);
        }
        removeCreated(begin.missing, base);
        break;
      }
      case "mkdir": {
        removeCreated(begin.missing, base);
        break;
      }
      case "remove-owned": {
        const pre = begin.pre;
        if (!pre || pre.kind === "absent") {
          break;
        }
        const current = await state(op.path);
        if (current === preHash(pre)) {
          break;
        }
        // A directory still holding locally edited files is restored around them.
        const merge = current !== null && pre.kind === "tree" && occupied.has(op.path);
        if (current !== null && !merge) {
          keep(op.path, `occupied since ${label} removed it`);
          break;
        }
        await restore(pre, op.path);
        if (merge) {
          break;
        }
        simulated.set(op.path, preHash(pre));
        break;
      }
      case "rmdir": {
        if (!progress.done.kept && (await state(op.path)) === null) {
          push({ kind: "mkdir", path: op.path });
        }
        break;
      }
      case "host-exec": {
        if (!progress.done.effective) {
          break;
        }
        if (op.compensate === null) {
          remaining.push(`${op.argv.join(" ")} (${op.step}; irreversible)`);
          break;
        }
        // Inverses run where the original ran: the recorded project root.
        const cwd =
          op.cwd === undefined
            ? {}
            : {
                cwd: op.cwd,
                ...(op.cwdIdentity === undefined ? {} : { cwdIdentity: op.cwdIdentity }),
              };
        if (op.tolerateAlreadyAbsent) {
          // Undo an unregistration by registering again.
          push({
            argv: op.compensate,
            compensate: op.argv,
            ...cwd,
            kind: "host-exec",
            step: "rollback",
            tolerateAlreadyPresent: true,
          });
          break;
        }
        if (baseHolds(op.argv)) {
          // The restored receipt still lists this registration: undoing it
          // would leave that record pointing at nothing.
          remaining.push(
            `${op.compensate.join(" ")} (kept: the restored generation still records it)`,
          );
          break;
        }
        const created = receipt.registrations.some((registration) =>
          sameArgv(registration.argv, op.argv),
        );
        if (!created) {
          // Never undo a registration the receipt does not record as created.
          remaining.push(`${op.argv.join(" ")} (not recorded as created by ${label}; left as is)`);
          break;
        }
        // Another scope that still records the same registration keeps it:
        // the inverse uninstall is retained and reported, not run (#584).
        if (held.has(index)) {
          remaining.push(
            `${op.compensate.join(" ")} (kept: another scope still records this registration)`,
          );
          break;
        }
        push({
          argv: op.compensate,
          compensate: op.argv,
          ...cwd,
          kind: "host-exec",
          step: "rollback",
          tolerateAlreadyAbsent: true,
        });
        break;
      }
    }
  }
  if (txn.intent.kind === "migrate" && kept.length) {
    throw new Error(`Cannot safely restore the legacy state: ${kept.join(", ")}`);
  }
  const to = txn.intent.base.generation;
  return {
    from: receipt.generation,
    kept,
    ops,
    remaining,
    retained,
    text: formatRollback(scope, receipt.generation, to, ops, kept, remaining, env),
    to,
  };
}

/** Start marker of any managed block, capturing its key. */
const BLOCK_START = /^<!-- >>> ai-skills:(\S+) sha256:/gm;

/**
 * The inverse of one generation's shared-file write when the file was edited
 * since: each managed block the generation added or changed is restored to
 * its earlier body (or removed) while it still holds exactly the bytes the
 * generation wrote; an edited block is kept and reported. A file the
 * generation created that is left with nothing in it is removed.
 *
 * @returns The op to apply, or null when nothing can be undone.
 */
async function undoMarkerBlocks(
  txn: JournalTxn,
  op: { path: string; hash: string; mode?: number; shared?: true; confined?: true },
  pre: Preimage,
  current: string,
  label: string,
  keep: (path: string, why: string) => void,
  simulated?: Uint8Array | null,
): Promise<JournalOp | null> {
  const decode = decodeShared;
  let written: string;
  let before: string;
  let text: string;
  try {
    written = decode(await txn.readObject("post", op.hash));
    before = pre.kind === "file" ? decode(await txn.readObject("pre", pre.hash)) : "";
    // The bytes an earlier-planned inverse on this path leaves, else the disk.
    text = simulated instanceof Uint8Array ? decode(simulated) : decode(await readFile(op.path));
  } catch {
    keep(op.path, `edited locally since ${label}`);
    return null;
  }
  const original = text;
  // Keys from both sides: a block the generation wrote or changed, and a
  // block it retired (present before, absent from what it wrote).
  const keys = new Set(
    [...before.matchAll(BLOCK_START), ...written.matchAll(BLOCK_START)].map((match) => match[1]!),
  );
  for (const key of keys) {
    try {
      const ours = findMarkerBlock(written, key);
      const earlier = findMarkerBlock(before, key);
      if (ours?.body === earlier?.body) {
        continue;
      }
      const now = findMarkerBlock(text, key);
      if (!ours) {
        // Retired by this generation: put it back unless something is there.
        if (earlier && !now) {
          text = upsertMarkerBlock(text, key, earlier.body, op.path);
        }
        continue;
      }
      if (!now) {
        continue;
      }
      if (blockHash(now.body) !== blockHash(ours.body)) {
        keep(op.path, `the ai-skills block for ${key} was edited since ${label}`);
        continue;
      }
      text = earlier
        ? upsertMarkerBlock(text, key, earlier.body, op.path)
        : removeMarkerBlock(text, key, op.path);
    } catch (error) {
      keep(op.path, error instanceof Error ? error.message : String(error));
    }
  }
  if (text === original) {
    if (text !== written) {
      keep(op.path, `edited locally since ${label}`);
    }
    return null;
  }
  if (text === "" && pre.kind === "absent") {
    return { expectHash: current, kind: "remove-owned", path: op.path };
  }
  const content = new TextEncoder().encode(text);
  return {
    ...(op.confined ? { confined: true as const } : {}),
    content,
    expectHash: current,
    hash: sha256(content),
    kind: "write-file",
    ...(op.mode === undefined ? {} : { mode: op.mode }),
    path: op.path,
    shared: true,
  };
}

/** Shared-file bytes as `readShared` reads them: a byte-order mark stays in the text. */
function decodeShared(bytes: Uint8Array): string {
  return new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
}

/**
 * Re-apply the current repository policy before a project rollback writes or
 * deletes anything: a path tracked since the generation was applied is the
 * repository's now, exactly as `remove` treats it.
 *
 * @throws {PolicyBlockedError} Naming every protected tracked path.
 */
async function guardRollbackPaths(
  options: RollbackOptions,
  receipt: Receipt | null,
  ops: readonly PlannedOp[],
): Promise<void> {
  if (options.scope !== "project") {
    return;
  }
  const cwd = options.env?.cwd ?? process.cwd();
  const repo = await readRepoContext(cwd, options.git);
  if (!repo) {
    return;
  }
  const paths = ops.flatMap(({ op }) => {
    if (op.kind === "host-exec" || op.kind === "mkdir" || op.kind === "rmdir") {
      return [];
    }
    // A marker block is owned by key, never as a file: under committed output
    // its hash check is the ownership check (as on remove), while excluded
    // output still never edits a tracked file.
    if (op.kind === "write-file" && op.shared && repo.output === "committed") {
      return [];
    }
    return [op.path];
  });
  await guardTrackedRemovals(
    paths,
    repo,
    new Set(Object.keys(receipt?.paths ?? {})),
    nodeReadOnlyFs,
  );
}

/**
 * Load the journal kept for the receipt's generation.
 *
 * @throws {Error} When it was pruned or belongs to a different history.
 */
async function loadGeneration(scopeDir: string, receipt: Receipt): Promise<JournalTxn> {
  const dir = join(scopeDir, "generations", String(receipt.generation));
  let txn;
  try {
    txn = await JournalTxn.load(dir);
  } catch (error) {
    if (error instanceof Error && error.message.startsWith("Unreadable transaction journal")) {
      throw new Error(
        `Cannot roll back generation ${receipt.generation}: its preimages are no longer kept ` +
          "(raise --keep-generations to retain more history)",
      );
    }
    throw error;
  }
  if (txn.intent.kind === "rollback" || txn.intent.base.generation !== receipt.generation - 1) {
    throw new Error(
      `Generation ${receipt.generation} journal at ${dir} does not match the receipt`,
    );
  }
  return txn;
}

function formatRollback(
  scope: Scope,
  from: number,
  to: number,
  ops: PlannedOp[],
  kept: string[],
  remaining: string[],
  env: LockEnvironment,
): string {
  const show = (path: string) => displayPath(path, env);
  const lines = [`rollback\t${scope}\tgeneration ${from} -> ${to}`];
  for (const { op } of ops) {
    switch (op.kind) {
      case "write-file":
        lines.push(`op\twrite-file\t${show(op.path)}\tsha256:${op.hash}`);
        break;
      case "remove-owned":
        lines.push(`op\tremove-owned\t${show(op.path)}\texpect:${op.expectHash}`);
        break;
      case "symlink":
        lines.push(`op\tsymlink\t${show(op.path)}\t-> ${show(op.target)}`);
        break;
      case "mkdir":
      case "rmdir":
        lines.push(`op\t${op.kind}\t${show(op.path)}`);
        break;
      case "host-exec":
        lines.push(`op\thost-exec\t${op.argv.map(show).join(" ")}`);
        break;
    }
  }
  for (const item of kept) {
    lines.push(`kept\t${show(item)}`);
  }
  for (const item of remaining) {
    lines.push(`remaining\t${item}`);
  }
  if (ops.length === 0) {
    lines.push("nothing to change on disk");
  }
  return lines.join("\n");
}

function displayPath(path: string, env: LockEnvironment): string {
  const cwd = env.cwd ?? process.cwd();
  const home = env.home ?? homedir();
  for (const [base, label] of [
    [cwd, "."],
    [home, "~"],
  ] as const) {
    if (path === base) {
      return label;
    }
    if (path.startsWith(`${base}/`)) {
      return `${label}${path.slice(base.length)}`;
    }
  }
  return path;
}

function sameArgv(left: string[], right: string[]): boolean {
  return left.length === right.length && left.every((item, at) => item === right[at]);
}
