import { readdir, rename, rm } from "node:fs/promises";
import { join, sep } from "node:path";

import { sha256 } from "../adapters/fs.ts";
import { aliasOwner } from "../modes/plan.ts";
import type { StateScope as Scope } from "../adapters/types.ts";
import { readLockfile } from "../lockfile.ts";
import type { GatewayLock, LockEnvironment, PluginLockEntry } from "../lockfile.ts";
import { getPackageVersion } from "../package-version.ts";
import { fsyncPath, isCode, mkdirDurable, writeDurable } from "./durable.ts";
import {
  acquireStateLock,
  currentHash,
  JournalTxn,
  PlanApplyError,
  preHash,
  resultHash,
} from "./journal.ts";
import type { ApplyHooks, JournalOp, NextState, OpOrigin, TxnKind } from "./journal.ts";
import { readReceipt, readReceiptFile, receiptView, scopeStateDir, stateRoot } from "./receipts.ts";
import type { HostRegistration, OwnedPath, Receipt } from "./receipts.ts";

/** Generations whose preimages are kept for `rollback` by default. */
export const DEFAULT_KEEP_GENERATIONS = 1;

/** Test and tuning hooks commands accept for their transaction. */
export type JournalHooks = Omit<ApplyHooks, "exec"> & {
  failBeforeCommit?: boolean;
  lockWaitMs?: number;
};

/** Options shared by every state session. */
export interface SessionOptions {
  scope: Scope;
  env?: LockEnvironment;
  /** Host runner and io for recovery and the transaction. */
  hooks?: ApplyHooks;
  lockWaitMs?: number;
  /** Recovery and lock notices (default: stderr). */
  report?: (line: string) => void;
}

/** An op with the plugin/lane it belongs to and the roots it must stay inside. */
export interface PlannedOp {
  op: JournalOp;
  origin: OpOrigin;
  roots: string[];
  /** Trusted project directory every directory down to the op must be real under. */
  base?: string;
}

/** Run-time removals and host steps a transaction journals as it goes. */
export interface DynamicOps {
  /**
   * Remove a file or symlink like `unlink` (an absent path throws `ENOENT`),
   * journaling its preimage first. With `expectHash`, a file whose content
   * no longer matches is left alone and the call throws `ECHANGED`.
   * `base` overrides the transaction's trusted directory for this op (and
   * its inverse): every directory below it down to the path must be real.
   */
  removeFile(path: string, expectHash?: string, base?: string): Promise<void>;
  /** Remove an empty directory like `rmdir` (a non-empty one throws). */
  removeDir(path: string, base?: string): Promise<void>;
  /** Run a host step; resolves to whether it changed host state. */
  exec(op: Extract<JournalOp, { kind: "host-exec" }>, origin: OpOrigin): Promise<boolean>;
  /**
   * Rewrite a shared file the gateway does not own (an exclude or marker
   * block edit), journaling its preimage first. `root` is the file itself.
   * `expectHash` is the hash the content was computed from (`null`: absent);
   * a file changed since then is refused rather than overwritten.
   */
  writeShared(
    path: string,
    content: Uint8Array,
    expectHash: string | null,
    confined?: boolean,
    base?: string,
  ): Promise<void>;
}

/** What `transact` commits. */
export interface TransactArgs {
  kind: TxnKind;
  ops: PlannedOp[];
  next: NextState;
  /** Owner and roots for dynamic removals. */
  dynamicOrigin?: { origin: OpOrigin; roots: string[]; base?: string };
  dynamic?: (ops: DynamicOps) => Promise<void>;
  /**
   * Check the applied result before the commit point; a failure compensates
   * every applied op like any other failure.
   */
  verify?: () => Promise<void>;
  hooks?: ApplyHooks & { failBeforeCommit?: boolean };
  keepGenerations?: number | null;
  rollbackOf?: number;
}

/** A locked view of one scope's installed state. */
export interface StateSession {
  scope: Scope;
  env: LockEnvironment;
  /** Installed plugins: the receipt's, or the legacy lock v2's when none exists. */
  view: GatewayLock;
  receipt: Receipt | null;
  scopeDir: string;
  root: string;
  transact(args: TransactArgs): Promise<Receipt>;
}

/**
 * Run `run` holding the state lock, after recovering interrupted transactions.
 *
 * Every mutating command goes through here: it takes the exclusive lock,
 * resumes or compensates any journal left by a crash, then reads the scope's
 * installed state. The lock is released when `run` settles.
 *
 * @throws {Error} When the lock stays busy, or recovery cannot converge (the
 *   message names the journal kept for inspection).
 */
export async function withStateSession<T>(
  options: SessionOptions,
  run: (session: StateSession) => Promise<T>,
): Promise<T> {
  const env = options.env ?? {};
  const report = options.report ?? ((line: string) => console.warn(line));
  const release = await acquireStateLock(join(stateRoot(env), "lock"), {
    onStale: (holder) =>
      report(
        holder
          ? `recovered a stale state lock left by pid ${holder.pid} (started ${holder.startedAt})`
          : "recovered a torn state lock",
      ),
    ...(options.lockWaitMs === undefined ? {} : { waitMs: options.lockWaitMs }),
  });
  try {
    await recoverPending(env, options.hooks ?? {}, report);
    const { dir, root } = await scopeStateDir(options.scope, env);
    const receipt = await readReceipt(options.scope, env);
    const view = receipt ? receiptView(receipt) : await readLockfile(options.scope, env);
    const session: StateSession = {
      env,
      receipt,
      root,
      scope: options.scope,
      scopeDir: dir,
      transact: (args) =>
        transact(session, { ...args, hooks: { ...options.hooks, ...args.hooks } }, report),
      view,
    };
    return await run(session);
  } finally {
    await release();
  }
}

/**
 * Take the lock and run recovery only (`sk doctor --repair`).
 *
 * @returns Report lines for every transaction recovered.
 */
export async function recoverState(
  env: LockEnvironment = {},
  hooks: ApplyHooks = {},
  options: { lockWaitMs?: number } = {},
): Promise<string[]> {
  const lines: string[] = [];
  const release = await acquireStateLock(join(stateRoot(env), "lock"), {
    onStale: () => lines.push("recovery\tlock\tstale lock recovered"),
    ...(options.lockWaitMs === undefined ? {} : { waitMs: options.lockWaitMs }),
  });
  try {
    await recoverPending(env, hooks, (line) => lines.push(line));
  } finally {
    await release();
  }
  return lines;
}

/**
 * Resume or compensate every transaction left in the journal.
 *
 * A committed transaction (its id is the scope receipt's) is archived. An
 * incomplete one rolls forward when its plan is fully recorded and every
 * remaining precondition still holds; otherwise it is compensated from its
 * preimages. When compensation cannot finish, recovery stops and names the
 * journal; it never guesses. Must run under the state lock.
 *
 * @throws {Error} On an unreadable or unknown-version journal, or incomplete compensation.
 */
export async function recoverPending(
  env: LockEnvironment,
  hooks: ApplyHooks,
  report: (line: string) => void,
): Promise<void> {
  const journalRoot = join(stateRoot(env), "journal");
  let names: string[];
  try {
    names = (await readdir(journalRoot)).sort();
  } catch (error) {
    if (isCode(error, "ENOENT")) {
      return;
    }
    throw error;
  }
  for (const name of names) {
    const dir = join(journalRoot, name);
    if (name.endsWith(".tmp")) {
      // Never published: no op ran, so there is nothing to undo.
      await rm(dir, { force: true, recursive: true });
      report(`recovery\t${name}\tdiscarded\tunpublished transaction`);
      continue;
    }
    const txn = await JournalTxn.load(dir);
    const receipt = await readReceiptFile(
      join(txn.intent.scopeDir, "receipt.json"),
      txn.intent.scope,
    );
    if (receipt?.txn === txn.id || (!receipt && txn.intent.next.restoreLegacy)) {
      await archive(txn, receipt ?? txn.intent.next.restore!);
      report(`recovery\t${txn.id}\tcommitted\tarchived the committed transaction`);
      continue;
    }
    if (!txn.isCompensating && sameBase(receipt, txn.intent.base)) {
      const blocker = await txn.rollForwardBlocker();
      if (blocker === null) {
        try {
          await txn.applyFrom(txn.nextPending(), hooks);
          const committed = await commit(txn, report);
          report(
            `recovery\t${txn.id}\trolled-forward\t${txn.intent.kind} generation ${committed.generation}`,
          );
          continue;
        } catch (error) {
          report(`recovery\t${txn.id}\troll-forward-failed\t${message(error)}`);
        }
      } else {
        report(`recovery\t${txn.id}\tcannot-roll-forward\t${blocker}`);
      }
    }
    const result = await txn.compensate(hooks);
    for (const kept of result.kept) {
      report(`recovery\t${txn.id}\tkept\t${kept}`);
    }
    for (const remaining of result.remaining) {
      report(`recovery\t${txn.id}\tremaining\t${remaining}`);
    }
    if (result.failures.length > 0) {
      throw new Error(
        `Recovery stopped: transaction ${txn.id} could not be compensated ` +
          `(${result.failures.join("; ")}). Its journal is kept at ${txn.dir}; fix the cause ` +
          "and re-run, or inspect it before removing it by hand.",
      );
    }
    await txn.discard();
    report(`recovery\t${txn.id}\tcompensated\t${txn.intent.kind} undone; previous generation kept`);
  }
}

/**
 * Open, apply and commit one transaction in a session.
 */
async function transact(
  session: StateSession,
  args: TransactArgs,
  report: (line: string) => void,
): Promise<Receipt> {
  const hooks = args.hooks ?? {};
  const txn = await JournalTxn.open({
    base: {
      generation: session.receipt?.generation ?? 0,
      txn: session.receipt?.txn ?? null,
    },
    baseState: { plugins: session.view.plugins, receipt: session.receipt },
    journalRoot: join(stateRoot(session.env), "journal"),
    keepGenerations: args.keepGenerations ?? DEFAULT_KEEP_GENERATIONS,
    kind: args.kind,
    next: args.next,
    ops: args.ops,
    // Recovery cannot repeat a verify step, so such a transaction is never
    // rolled forward from the journal: it is compensated instead.
    planned: args.dynamic === undefined && args.verify === undefined,
    root: session.root,
    scope: session.scope,
    scopeDir: session.scopeDir,
    ...(args.rollbackOf === undefined ? {} : { rollbackOf: args.rollbackOf }),
  });
  try {
    await txn.applyFrom(0, hooks);
    if (args.dynamic) {
      await args.dynamic(dynamicOps(txn, args.dynamicOrigin, hooks));
    }
    await args.verify?.();
    if (hooks.failBeforeCommit) {
      throw new Error("injected failure before commit");
    }
  } catch (error) {
    const result = await txn.compensate(hooks);
    const original = message(error);
    if (result.failures.length > 0) {
      throw new PlanApplyError(
        `${original} (rollback also failed: ${result.failures.join("; ")}; the journal is ` +
          `kept at ${txn.dir} and the next command retries recovery)`,
        result.remaining,
        result.kept,
      );
    }
    await txn.discard();
    for (const kept of result.kept) {
      report(`kept ${kept}`);
    }
    throw new PlanApplyError(
      result.remaining.length > 0
        ? `${original} (still in effect after rollback: ${result.remaining.join("; ")})`
        : original,
      result.remaining,
      result.kept,
    );
  }
  return commit(txn, report);
}

/**
 * Commit: replace the receipt atomically, then archive the journal.
 *
 * Archiving happens after the commit point; if it fails, the journal stays
 * and the next recovery archives it.
 */
async function commit(txn: JournalTxn, report: (line: string) => void): Promise<Receipt> {
  const base = await txn.baseState();
  const receipt = buildReceipt(txn, base.receipt);
  const path = join(txn.intent.scopeDir, "receipt.json");
  if (txn.intent.kind === "rollback" && txn.intent.next.restoreLegacy) {
    await rm(path);
    await fsyncPath(txn.intent.scopeDir);
  } else {
    await writeDurable(path, `${JSON.stringify(receipt, null, 2)}\n`);
  }
  try {
    await archive(txn, receipt);
  } catch (error) {
    report(
      `warning: committed generation ${receipt.generation} but could not archive its journal ` +
        `${txn.dir} (${message(error)}); the next command finishes it`,
    );
  }
  return receipt;
}

/**
 * Move a committed journal to the scope's generations (or drop a rollback's),
 * then prune generations beyond the retention count.
 */
async function archive(txn: JournalTxn, receipt: Receipt): Promise<void> {
  const generations = join(txn.intent.scopeDir, "generations");
  if (txn.intent.kind === "rollback") {
    if (txn.intent.rollbackOf !== undefined) {
      await rm(join(generations, String(txn.intent.rollbackOf)), {
        force: true,
        recursive: true,
      });
    }
    await txn.discard();
  } else {
    await mkdirDurable(generations);
    const target = join(generations, String(receipt.generation));
    await rm(target, { force: true, recursive: true });
    await rename(txn.dir, target);
    await fsyncPath(generations);
    await fsyncPath(join(txn.dir, ".."));
  }
  await pruneGenerations(generations, receipt.generation, txn.intent.keepGenerations);
}

/**
 * Keep the newest `keep` generations up to `current`; drop older and orphaned ones.
 */
export async function pruneGenerations(dir: string, current: number, keep: number): Promise<void> {
  let names: string[];
  try {
    names = await readdir(dir);
  } catch (error) {
    if (isCode(error, "ENOENT")) {
      return;
    }
    throw error;
  }
  for (const name of names) {
    const generation = Number(name);
    if (!/^\d+$/.test(name) || generation > current || generation <= current - keep) {
      await rm(join(dir, name), { force: true, recursive: true });
    }
  }
}

/**
 * The receipt a transaction commits: the base receipt plus every done op.
 */
export function buildReceipt(txn: JournalTxn, base: Receipt | null): Receipt {
  const intent = txn.intent;
  const committedAt = new Date().toISOString();
  if (intent.kind === "rollback" && intent.next.restore) {
    return { ...intent.next.restore, committedAt, txn: intent.txn };
  }
  const paths: Record<string, OwnedPath> = {
    ...base?.paths,
    ...intent.next.importedPaths,
  };
  let registrations: HostRegistration[] = [...(base?.registrations ?? [])];
  for (const { index, item } of txn.doneOps()) {
    const op = item.op;
    const progress = txn.opAt(index).progress!;
    switch (op.kind) {
      case "write-file":
      case "symlink": {
        if (op.kind === "write-file" && op.shared) {
          // Exclude and marker-block edits never make the file owned.
          break;
        }
        const pre = progress.begin?.pre;
        paths[op.path] = {
          hash: resultHash(op)!,
          owner: item.origin.owner,
          previousHash: pre ? preHash(pre) : null,
        };
        break;
      }
      case "remove-owned": {
        for (const key of Object.keys(paths)) {
          if (key === op.path || key.startsWith(`${op.path}${sep}`)) {
            delete paths[key];
          }
        }
        break;
      }
      case "host-exec": {
        if (op.tolerateAlreadyAbsent) {
          registrations = registrations.filter(
            (registration) => !sameArgv(registration.compensate, op.argv),
          );
        } else if (progress.done?.effective && !progress.done.uncertain) {
          registrations = registrations.filter(
            (registration) => !sameArgv(registration.argv, op.argv),
          );
          registrations.push({
            argv: op.argv,
            compensate: op.compensate,
            owner: item.origin.owner,
            txn: intent.txn,
          });
        }
        break;
      }
      default:
        break;
    }
  }
  const legacyLockHash = intent.next.legacyLockHash ?? base?.legacyLockHash;
  const owners = new Set(Object.keys(intent.next.plugins));
  // Shared content a removed plugin wrote but a remaining one still uses
  // (a skill store) passes to that consumer with its recorded hashes.
  for (const [path, owner] of Object.entries(intent.next.transfer ?? {})) {
    if (paths[path] && owners.has(owner)) {
      paths[path] = { ...paths[path], owner };
    }
  }
  return {
    // Removed plugins drop their aliases, so a removed capability's
    // destination is free again.
    aliases: Object.fromEntries(
      Object.entries(intent.next.aliases ?? base?.aliases ?? {}).filter(([key]) =>
        owners.has(aliasOwner(key)),
      ),
    ),
    ...(legacyLockHash ? { legacyLockHash } : {}),
    artifactDigest: intent.next.artifactDigest,
    committedAt,
    configKeys: Object.fromEntries(
      Object.entries(intent.next.configKeys ?? base?.configKeys ?? {}).filter(([, value]) =>
        owners.has(value.owner),
      ),
    ),
    fingerprints: {
      adapters: {
        ...base?.fingerprints.adapters,
        ...intent.next.fingerprints.adapters,
      },
      policy: intent.next.fingerprints.policy,
    },
    gatewayVersion: getPackageVersion(),
    generation: intent.base.generation + 1,
    paths: Object.fromEntries(Object.entries(paths).filter(([, value]) => owners.has(value.owner))),
    plugins: intent.next.plugins,
    ...projectionsFor(intent.next.projections ?? base?.projections, owners),
    // An irreversible registration (a marketplace add) outlives its owner:
    // keeping it lets a later "already exists" be matched to it (#584).
    registrations: registrations.filter(
      (registration) => owners.has(registration.owner) || registration.compensate === null,
    ),
    root: intent.root,
    scope: intent.scope,
    txn: intent.txn,
    version: 1,
  };
}

/**
 * Semantic-loss records of the remaining plugins; omitted when none remain,
 * so a receipt without losses keeps its earlier shape.
 */
function projectionsFor(
  records: Receipt["projections"],
  owners: ReadonlySet<string>,
): Pick<Receipt, "projections"> {
  const kept = Object.entries(records ?? {}).filter(([, record]) => owners.has(record.owner));
  return kept.length > 0 ? { projections: Object.fromEntries(kept) } : {};
}

/**
 * The receipt to restore when undoing a generation: its base receipt, or a
 * generation-0 receipt holding the plugins read before the first commit.
 */
export function restoreReceipt(
  base: { receipt: Receipt | null; plugins: Record<string, PluginLockEntry> },
  intent: { scope: Scope; root: string },
): Receipt {
  if (base.receipt) {
    return base.receipt;
  }
  return {
    aliases: {},
    artifactDigest: null,
    committedAt: new Date(0).toISOString(),
    configKeys: {},
    fingerprints: { adapters: {}, policy: null },
    gatewayVersion: getPackageVersion(),
    generation: 0,
    paths: {},
    plugins: base.plugins,
    registrations: [],
    root: intent.root,
    scope: intent.scope,
    txn: "",
    version: 1,
  };
}

function dynamicOps(
  txn: JournalTxn,
  owner: TransactArgs["dynamicOrigin"],
  hooks: ApplyHooks,
): DynamicOps {
  const origin = owner?.origin ?? { adapter: "gateway", host: "", owner: "" };
  const roots = owner?.roots ?? [];
  const base = owner?.base;
  return {
    async removeFile(path, expectHash, opBase) {
      const hash = await currentHash(path);
      if (hash === null) {
        throw Object.assign(new Error(`ENOENT: no such file or directory, unlink '${path}'`), {
          code: "ENOENT",
        });
      }
      if (expectHash !== undefined && hash !== expectHash) {
        // Edited since it was recorded: the caller keeps it.
        throw Object.assign(new Error(`${path} changed since it was installed`), {
          code: "ECHANGED",
        });
      }
      if (hash.startsWith("tree:")) {
        throw Object.assign(
          new Error(`EISDIR: illegal operation on a directory, unlink '${path}'`),
          {
            code: "EISDIR",
          },
        );
      }
      await txn.applyDynamic(
        { expectHash: hash, kind: "remove-owned", path },
        origin,
        roots,
        hooks,
        opBase ?? base,
      );
    },
    async removeDir(path, opBase) {
      const done = await txn.applyDynamic(
        { kind: "rmdir", path },
        origin,
        roots,
        hooks,
        opBase ?? base,
      );
      if (done.kept) {
        throw Object.assign(new Error(`ENOTEMPTY: directory not removed, rmdir '${path}'`), {
          code: "ENOTEMPTY",
        });
      }
    },
    async exec(op, opOrigin) {
      const done = await txn.applyDynamic(op, opOrigin, [], hooks);
      return Boolean(done.effective);
    },
    async writeShared(path, content, expectHash, confined, opBase) {
      await txn.applyDynamic(
        {
          content,
          expectHash,
          hash: sha256(content),
          kind: "write-file",
          path,
          shared: true,
          ...(confined ? { confined: true as const } : {}),
        },
        { ...origin, owner: "" },
        [path],
        hooks,
        // A marker file inside the project (or home) keeps the trusted base.
        confined ? (opBase ?? base) : undefined,
      );
    },
  };
}

function sameBase(
  receipt: Receipt | null,
  base: { generation: number; txn: string | null },
): boolean {
  return (receipt?.generation ?? 0) === base.generation && (receipt?.txn ?? null) === base.txn;
}

function sameArgv(left: string[] | null, right: string[]): boolean {
  return (
    left !== null && left.length === right.length && left.every((item, at) => item === right[at])
  );
}

function message(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
