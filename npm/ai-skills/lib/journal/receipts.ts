import { createHash } from "node:crypto";
import { constants } from "node:fs";
import { lstat, open, readdir, readFile, realpath } from "node:fs/promises";
import { homedir } from "node:os";
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from "node:path";

import { MODES, ROLES, SEMANTIC_FIELDS } from "../adapters/types.ts";
import type { AdapterId, ProjectionRecord, StateScope as Scope } from "../adapters/types.ts";
import { arePluginEntriesValid, LOCKFILE_VERSION, readLockfile } from "../lockfile.ts";
import type { GatewayLock, LockEnvironment, PluginLockEntry } from "../lockfile.ts";
import { isTrulyAbsent } from "../absent.ts";
import { isCode, writeDurable } from "./durable.ts";

/** Receipt schema version this gateway reads and writes. */
export const RECEIPT_VERSION = 1;

/**
 * Environment variable that relocates the machine-local state root when no
 * explicit home is passed (sandboxes and the test suite).
 */
export const STATE_DIR_ENV = "AI_SKILLS_STATE_DIR";

/** Where state paths are resolved from. */
export interface StateEnvironment {
  cwd?: string;
  home?: string;
}

/** A path the gateway owns, with the hash it installed and the one it replaced. */
export interface OwnedPath {
  hash: string;
  previousHash: string | null;
  owner: string;
}

/** A host CLI registration this gateway created (not one it found present). */
export interface HostRegistration {
  owner: string;
  argv: string[];
  /** Argv that undoes the registration; null when the step is irreversible. */
  compensate: string[] | null;
  txn: string;
}

/**
 * Machine-local install receipt for one scope (ADR 0010).
 *
 * The receipt is the commit point of every transaction: replacing it
 * atomically is what makes a generation current.
 */
export interface Receipt {
  /** Exact source bytes adopted by the original lock migration. */
  legacyLockHash?: string;
  version: typeof RECEIPT_VERSION;
  generation: number;
  scope: Scope;
  /** Real path of the project root (project scope) or the home directory. */
  root: string;
  /** Transaction that wrote this receipt. */
  txn: string;
  committedAt: string;
  gatewayVersion: string;
  /** Digest of the installed artifact; null until artifacts are delivered (#386). */
  artifactDigest: string | null;
  fingerprints: {
    adapters: Partial<Record<AdapterId, string>>;
    /** No delivery policy is evaluated yet (#582); null until one is. */
    policy: string | null;
  };
  paths: Record<string, OwnedPath>;
  /**
   * Content owned by key (marker blocks). `created` records that the gateway
   * created the shared file, so it may go once nothing else is left in it.
   */
  configKeys: Record<
    string,
    { owner: string; hash: string; created?: true; claim?: import("../adapters/config.ts").Claim }
  >;
  registrations: HostRegistration[];
  aliases: Record<string, string>;
  /**
   * Semantic losses delivered (accepted widening or narrowing), keyed by
   * `aliasKey()`. Absent when nothing installed lost a field.
   */
  projections?: Record<string, ProjectionRecord>;
  /** Per-plugin install records (the facts lock v2 used to hold). */
  plugins: Record<string, PluginLockEntry>;
}

/**
 * Root of all machine-local state: `~/.ai-skills/state`.
 */
export function stateRoot(environment: StateEnvironment = {}): string {
  if (environment.home !== undefined) {
    return join(environment.home, ".ai-skills", "state");
  }
  const override = process.env[STATE_DIR_ENV];
  return override ? resolve(override) : join(homedir(), ".ai-skills", "state");
}

/**
 * Directory holding one scope's receipt and generations.
 *
 * Project scope is keyed by the sha256 of the project root's real path, so
 * nothing machine-local is written into the repository.
 *
 * @throws {Error} When the project root does not exist, or when the state
 *   root would lie inside the git repository holding the project.
 */
export async function scopeStateDir(
  scope: Scope,
  environment: StateEnvironment = {},
): Promise<{ dir: string; root: string }> {
  const state = stateRoot(environment);
  if (scope === "global") {
    const home = environment.home ?? homedir();
    return { dir: join(state, "user"), root: await realpathOrSelf(home) };
  }
  const project = await realpath(environment.cwd ?? process.cwd());
  const realState = await realpathOrSelf(state);
  const repository = await enclosingRepository(project);
  if (repository !== null && isInside(realState, repository)) {
    throw new Error(
      `Refusing project-scope state: the state directory ${state} lies inside the ` +
        `repository ${repository}, so a receipt would land in it. Set ${STATE_DIR_ENV} ` +
        "to a directory outside the repository.",
    );
  }
  return { dir: join(state, "projects", projectKey(project)), root: project };
}

/**
 * Receipt key for a project root's real path.
 */
export function projectKey(realProjectRoot: string): string {
  return createHash("sha256").update(realProjectRoot).digest("hex");
}

/**
 * Path of a scope's receipt.
 */
export async function receiptPath(
  scope: Scope,
  environment: StateEnvironment = {},
): Promise<string> {
  return join((await scopeStateDir(scope, environment)).dir, "receipt.json");
}

/**
 * Read a scope's receipt, or null when none has been committed.
 *
 * @throws {Error} When the receipt has an unknown version or is malformed
 *   (fail closed: an unreadable receipt never reads as "nothing installed").
 */
export async function readReceipt(
  scope: Scope,
  environment: StateEnvironment = {},
): Promise<Receipt | null> {
  let path;
  try {
    path = await receiptPath(scope, environment);
  } catch (error) {
    // A project directory that does not exist has never committed a receipt.
    if (isCode(error, "ENOENT", "ENOTDIR")) {
      return null;
    }
    throw error;
  }
  return readReceiptFile(path, scope);
}

/**
 * Read the receipt at `path`, or null when it does not exist.
 *
 * @throws {Error} When the receipt is unknown-version or malformed.
 */
export async function readReceiptFile(path: string, scope?: Scope): Promise<Receipt | null> {
  let text;
  try {
    text = await readFile(path, "utf8");
  } catch (error) {
    // Only a receipt that is really missing reads as "nothing installed": a
    // dangling link (at the receipt or above it) fails closed.
    if (isCode(error, "ENOENT") && (await isTrulyAbsent(path))) {
      return null;
    }
    if (isCode(error, "ENOENT")) {
      throw new Error(`Unreadable install receipt ${path}: a link on its path is dangling`);
    }
    throw error;
  }
  return parseReceipt(text, path, scope);
}

/**
 * Parse and validate receipt text.
 *
 * @throws {Error} On an unknown version, a scope mismatch or a malformed field.
 */
export function parseReceipt(text: string, path: string, scope?: Scope): Receipt {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw new Error(`Invalid install receipt (not JSON): ${path}`);
  }
  if (!isRecord(value)) {
    throw new Error(`Invalid install receipt: ${path}`);
  }
  if (value.version !== RECEIPT_VERSION) {
    throw new Error(
      `Unsupported install receipt version ${JSON.stringify(value.version)} at ${path}; ` +
        `this gateway reads version ${RECEIPT_VERSION}. Upgrade @lgtm-hq/ai-skills.`,
    );
  }
  if (!isValidReceipt(value) || (scope !== undefined && value.scope !== scope)) {
    throw new Error(`Invalid install receipt: ${path}`);
  }
  // Older native receipts also listed the config file as an owned path.
  for (const entry of Object.values(value.configKeys)) {
    if (entry.claim) delete value.paths[entry.claim.file];
  }
  return value;
}

/**
 * Every project scope this machine has committed a receipt for, read from
 * `<state>/projects/<key>/receipt.json`. Only a receipt that is really
 * absent is skipped: a symlink (dangling or not), a non-directory key or a
 * receipt that cannot be read or parsed is listed as unreadable, so a
 * caller can fail closed.
 *
 * @throws {Error} When the projects directory exists but cannot be listed.
 */
export async function readProjectReceipts(
  environment: StateEnvironment = {},
): Promise<{ receipts: Receipt[]; unreadable: string[] }> {
  const projects = join(stateRoot(environment), "projects");
  const top = await lstat(projects).catch((error: unknown) => {
    if (isCode(error, "ENOENT")) {
      return null;
    }
    throw error;
  });
  if (!top) {
    // No project scope has state, unless a dangling link hides it.
    return (await isTrulyAbsent(projects))
      ? { receipts: [], unreadable: [] }
      : { receipts: [], unreadable: [projects] };
  }
  if (top.isSymbolicLink() || !top.isDirectory()) {
    return { receipts: [], unreadable: [projects] };
  }
  // Any other listing failure propagates: callers keep the registration.
  const keys = await readdir(projects);
  const receipts: Receipt[] = [];
  const unreadable: string[] = [];
  for (const key of keys.sort()) {
    const dir = join(projects, key);
    const path = join(dir, "receipt.json");
    try {
      const entry = await lstat(dir);
      if (entry.isSymbolicLink() || !entry.isDirectory()) {
        unreadable.push(dir);
        continue;
      }
      const info = await lstat(path).catch((error: unknown) => {
        if (isCode(error, "ENOENT")) {
          return null;
        }
        throw error;
      });
      if (!info) {
        continue;
      }
      if (!info.isFile()) {
        unreadable.push(path);
        continue;
      }
      const receipt = await readReceiptFile(path, "project");
      if (receipt) {
        receipts.push(receipt);
      } else {
        unreadable.push(path);
      }
    } catch {
      unreadable.push(path);
    }
  }
  return { receipts, unreadable };
}

/** File in a scope's state directory listing the marketplace adds the gateway ran. */
export const MARKETPLACE_ADDS = "marketplaces.json";

/**
 * Argv of every marketplace add this gateway ran in a scope, kept apart
 * from the receipt: an add cannot be undone on the host, so a failed or
 * rolled-back transaction must not lose the proof that the registration is
 * the gateway's own (#584). Unreadable or absent: none.
 */
export async function readMarketplaceAdds(
  scope: Scope,
  environment: StateEnvironment = {},
  warn: (message: string) => void = () => {},
): Promise<string[][]> {
  let dir;
  try {
    dir = (await scopeStateDir(scope, environment)).dir;
  } catch (error) {
    if (isCode(error, "ENOENT", "ENOTDIR")) {
      return [];
    }
    throw error;
  }
  return readMarketplaceAddsFile(join(dir, MARKETPLACE_ADDS), warn);
}

/**
 * Marketplace adds recorded at `path` (see `readMarketplaceAdds`).
 *
 * The record only ever widens what the gateway accepts as its own, so it is
 * read fail-closed: the scope directory and its state ancestors must be real
 * directories, and the file is opened without following a symlink and must
 * be a regular file. Anything unsafe or unreadable is no proof at all (a
 * collision is then refused), with a warning.
 */
export async function readMarketplaceAddsFile(
  path: string,
  warn: (message: string) => void = () => {},
): Promise<string[][]> {
  let text: string;
  try {
    if (!(await confinedProofDirectory(dirname(path)))) {
      return [];
    }
    const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW).catch(
      (error: unknown) => {
        if (isCode(error, "ENOENT")) {
          return null;
        }
        throw error;
      },
    );
    if (!handle) {
      return [];
    }
    try {
      if (!(await handle.stat()).isFile()) {
        throw new Error("it is not a regular file");
      }
      text = await handle.readFile("utf8");
    } finally {
      await handle.close();
    }
  } catch (error) {
    warn(
      `ignoring the marketplace add record ${path}: ${error instanceof Error ? error.message : String(error)}`,
    );
    return [];
  }
  try {
    const parsed: unknown = JSON.parse(text);
    return Array.isArray(parsed)
      ? parsed.filter(
          (argv): argv is string[] =>
            Array.isArray(argv) && argv.every((word) => typeof word === "string"),
        )
      : [];
  } catch {
    warn(`ignoring the marketplace add record ${path}: it is not valid JSON`);
    return [];
  }
}

/**
 * Whether a scope state directory (`<state>/user` or
 * `<state>/projects/<key>`) exists with every level down from the state root
 * a real directory. Absent: false. A symlinked or non-directory level throws.
 *
 * @throws {Error} Naming the level that is not a real directory.
 */
export async function confinedProofDirectory(dir: string): Promise<boolean> {
  const levels =
    basename(dirname(dir)) === "projects"
      ? [dirname(dirname(dir)), dirname(dir), dir]
      : [dirname(dir), dir];
  for (const level of levels) {
    const info = await lstat(level).catch((error: unknown) => {
      if (isCode(error, "ENOENT")) {
        return null;
      }
      throw error;
    });
    if (!info) {
      return false;
    }
    if (info.isSymbolicLink() || !info.isDirectory()) {
      throw new Error(`${level} is not a real directory`);
    }
  }
  return true;
}

/**
 * Replace a scope's receipt atomically (the transaction commit point).
 */
export async function writeReceipt(
  receipt: Receipt,
  environment: StateEnvironment = {},
): Promise<void> {
  await writeDurable(
    await receiptPath(receipt.scope, environment),
    `${JSON.stringify(receipt, null, 2)}\n`,
  );
}

/**
 * Installed state for a scope as the gateway reads it.
 *
 * A committed receipt is authoritative. Without one, an existing lock v2 file
 * is read (never written: #586 converts it) so earlier installs stay visible;
 * the first commit copies its entries into the receipt.
 *
 * @throws {Error} When the receipt or the legacy lock is invalid.
 */
export async function readInstallState(
  scope: Scope,
  environment: LockEnvironment = {},
): Promise<GatewayLock> {
  const receipt = await readReceipt(scope, environment);
  if (receipt) {
    return receiptView(receipt);
  }
  return readLockfile(scope, environment);
}

/**
 * Gateway-lock shaped view of a receipt for code that reads plugin entries.
 */
export function receiptView(receipt: Receipt): GatewayLock {
  return {
    gatewayVersion: receipt.gatewayVersion,
    plugins: receipt.plugins,
    scope: receipt.scope,
    version: LOCKFILE_VERSION,
  };
}

function isValidReceipt(
  value: Record<string, unknown>,
): value is Receipt & Record<string, unknown> {
  return (
    (value.legacyLockHash === undefined ||
      (typeof value.legacyLockHash === "string" && /^[a-f0-9]{64}$/.test(value.legacyLockHash))) &&
    Number.isInteger(value.generation) &&
    (value.generation as number) >= 0 &&
    (value.scope === "global" || value.scope === "project") &&
    typeof value.root === "string" &&
    typeof value.txn === "string" &&
    typeof value.committedAt === "string" &&
    typeof value.gatewayVersion === "string" &&
    (value.artifactDigest === null || typeof value.artifactDigest === "string") &&
    isRecord(value.fingerprints) &&
    isRecord(value.fingerprints.adapters) &&
    Object.values(value.fingerprints.adapters).every((item) => typeof item === "string") &&
    (value.fingerprints.policy === null || typeof value.fingerprints.policy === "string") &&
    isRecord(value.paths) &&
    Object.values(value.paths).every(isOwnedPath) &&
    isRecord(value.configKeys) &&
    Object.entries(value.configKeys).every(
      ([key, item]) =>
        isRecord(item) &&
        typeof item.owner === "string" &&
        typeof item.hash === "string" &&
        (item.created === undefined || item.created === true) &&
        (item.claim === undefined ? !key.startsWith("config:") : validClaim(key, item)),
    ) &&
    Array.isArray(value.registrations) &&
    value.registrations.every(isRegistration) &&
    isRecord(value.aliases) &&
    Object.values(value.aliases).every((item) => typeof item === "string") &&
    (value.projections === undefined ||
      (isRecord(value.projections) &&
        Object.entries(value.projections).every(([key, record]) => isProjection(key, record)))) &&
    isRecord(value.plugins) &&
    arePluginEntriesValid(value.plugins)
  );
}

/**
 * A well-formed semantic-loss record under its receipt key: known fields,
 * modes, scopes and roles; accepted losses widen and narrowed ones narrow;
 * `partial` exactly when something was lost; and the key and capability ID
 * name the same package, host, role and capability as the record.
 */
function isProjection(key: string, value: unknown): boolean {
  const isLoss = (effect: "narrowing" | "widening") => (loss: unknown) =>
    isRecord(loss) &&
    (SEMANTIC_FIELDS as readonly unknown[]).includes(loss.field) &&
    typeof loss.from === "string" &&
    typeof loss.to === "string" &&
    loss.effect === effect;
  if (
    !isRecord(value) ||
    !["capability", "owner", "host", "role", "id"].every(
      (field) => typeof value[field] === "string" && value[field] !== "",
    ) ||
    !(MODES as readonly unknown[]).includes(value.mode) ||
    (value.scope !== "user" && value.scope !== "project") ||
    !(ROLES as readonly unknown[]).includes(value.role) ||
    !Array.isArray(value.accepted) ||
    !value.accepted.every(isLoss("widening")) ||
    !Array.isArray(value.narrowed) ||
    !value.narrowed.every(isLoss("narrowing"))
  ) {
    return false;
  }
  const lost = value.accepted.length + value.narrowed.length;
  const suffix = `${value.owner}:${value.role}/${value.id}`;
  const capability = value.capability as string;
  return (
    value.state === (lost > 0 ? "partial" : "supported") &&
    (capability === suffix ||
      (capability.endsWith(`/${suffix}`) &&
        !capability.slice(0, -suffix.length - 1).includes("/"))) &&
    // `aliasKey()` of the record's identity.
    key ===
      [value.owner, value.host, value.role, value.id]
        .map((part) => encodeURIComponent(part as string))
        .join("/")
  );
}

function isOwnedPath(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value.hash === "string" &&
    (value.previousHash === null || typeof value.previousHash === "string") &&
    typeof value.owner === "string"
  );
}

function isRegistration(value: unknown): boolean {
  return (
    isRecord(value) &&
    typeof value.owner === "string" &&
    typeof value.txn === "string" &&
    isArgv(value.argv) &&
    (value.compensate === null || isArgv(value.compensate))
  );
}

function isArgv(value: unknown): boolean {
  return (
    Array.isArray(value) && value.length > 0 && value.every((item) => typeof item === "string")
  );
}

function validClaim(key: string, entry: Record<string, unknown>): boolean {
  const c = entry.claim;
  if (
    !isRecord(c) ||
    c.package !== entry.owner ||
    c.hash !== entry.hash ||
    typeof c.file !== "string" ||
    !isAbsolute(c.file) ||
    typeof c.host !== "string" ||
    typeof c.owner !== "string" ||
    typeof c.hash !== "string" ||
    !/^sha256:[0-9a-f]{64}$/.test(c.hash) ||
    !(
      c.previousHash === null ||
      (typeof c.previousHash === "string" && /^sha256:[0-9a-f]{64}$/.test(c.previousHash))
    ) ||
    !Array.isArray(c.created) ||
    !c.created.every(
      (x) =>
        typeof x === "string" &&
        (x === "" ||
          x === "hooks" ||
          x === "mcpServers" ||
          (typeof c.file === "string" && basename(c.file) === "hooks.json" && x === "version") ||
          x.startsWith("hooks.")),
    ) ||
    !Array.isArray(c.path) ||
    !c.path.every((x) => typeof x === "string" && x.length) ||
    key !== "config:" + JSON.stringify([c.file, ...c.path])
  )
    return false;
  return c.path[0] === "hooks"
    ? c.path.length === 3 && c.path[2] === c.hash && c.owner.includes(":lifecycle/")
    : c.path.length === 2 &&
        c.path[0] === (c.file.endsWith(".toml") ? "mcp_servers" : "mcpServers") &&
        c.owner.includes(":integration/");
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * Real path of `path`, resolving the longest existing prefix when the tail
 * does not exist yet.
 */
async function realpathOrSelf(path: string): Promise<string> {
  const absolute = resolve(path);
  try {
    return await realpath(absolute);
  } catch (error) {
    if (!isCode(error, "ENOENT", "ENOTDIR")) {
      throw error;
    }
  }
  const parent = dirname(absolute);
  if (parent === absolute) {
    return absolute;
  }
  return join(await realpathOrSelf(parent), basename(absolute));
}

/**
 * Root of the git work tree containing `path` (a `.git` entry), or null.
 */
async function enclosingRepository(path: string): Promise<string | null> {
  let current = path;
  for (;;) {
    try {
      await lstat(join(current, ".git"));
      return current;
    } catch (error) {
      if (!isCode(error, "ENOENT", "ENOTDIR")) {
        throw error;
      }
    }
    const parent = dirname(current);
    if (parent === current) {
      return null;
    }
    current = parent;
  }
}

function isInside(candidate: string, root: string): boolean {
  const offset = relative(root, candidate);
  return (
    offset === "" || (offset !== ".." && !offset.startsWith(`..${sep}`) && !isAbsolute(offset))
  );
}
