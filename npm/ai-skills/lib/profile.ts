/**
 * Delivery modes in the machine-local consumer profile (#578, #581).
 *
 * The profile (`~/.config/ai-skills/selection.yaml`, or under an absolute
 * `$XDG_CONFIG_HOME`) belongs to the engine: pins, excludes and denies are
 * written by `src/ai_skills_engine/install/profile.py`. The gateway reads policy
 * and writes only the `modes:` mapping (host ID to delivery mode), keeping every
 * other key exactly as parsed.
 */
import { mkdir, open, readFile, rm, stat } from "node:fs/promises";
import { dirname, isAbsolute, join } from "node:path";
import { parseDocument } from "yaml";

import { isKnownHost } from "./adapters/hosts.ts";
import type { Mode } from "./adapters/types.ts";
import { isCode, writeDurable } from "./journal/durable.ts";
import { decodePolicyText, parsePolicy } from "./policy/schema.ts";
import type { PolicyDocument } from "./policy/schema.ts";
import { isMode } from "./modes/plan.ts";

/** The profile's policy is consumer-authored. Recorded modes are preferences. */
export async function readProfilePolicy(path: string): Promise<PolicyDocument | undefined> {
  const document = await loadDocument(path);
  // loadPolicy has already lstat'ed the file. A missing target here is
  // a broken link or a concurrent removal and must not drop restrictions.
  if (!document) throw new Error(`${path}: cannot read profile policy`);
  if (document.warnings.length) throw new Error(`${path}: ${document.warnings[0]!.message}`);
  const value = document.toJS() as Record<string, unknown> | null;
  if (!value) throw new Error(`${path}: expected a profile mapping`);
  for (const key of Object.keys(value)) {
    if (
      ![
        "apiVersion",
        "artifacts",
        "exclude",
        "deny",
        "modes",
        "policy",
        "receipts",
        "gatewayImports",
        "overrides",
      ].includes(key)
    ) {
      throw new Error(`${path}: unknown profile key ${key}`);
    }
  }
  parseModes(value.modes, path);
  const policy = "policy" in value ? parsePolicy(value.policy, path) : undefined;
  if (value.deny == null) return policy;
  if (!Array.isArray(value.deny)) throw new Error(`${path}: invalid profile deny`);
  const origins = value.deny.map((entry: unknown) => {
    if (
      !entry ||
      typeof entry !== "object" ||
      Object.keys(entry).length !== 1 ||
      !("origin" in entry) ||
      typeof entry.origin !== "string" ||
      !/^\S+$/.test(entry.origin)
    ) {
      throw new Error(`${path}: invalid profile origin`);
    }
    return entry.origin;
  });
  return origins.length ? { ...policy, deny: { origins } } : policy;
}

/** After import, only the engine can remove files, even if its receipt is gone. */
export async function readGatewayDeliveries(path: string) {
  const profile = (await loadDocument(path))?.toJS();
  const imports: unknown = profile?.gatewayImports ?? [];
  if (!Array.isArray(imports) || !imports.every((id) => typeof id === "string"))
    throw new Error(`${path}: invalid gatewayImports`);
  const imported = new Set<string>(imports);
  const managed = new Map<string, string[]>();
  for (const [id, record] of Object.entries(profile?.receipts ?? {})) {
    if (record && typeof record === "object" && "transport" in record) {
      if (!("hosts" in record) || !Array.isArray(record.hosts) || !record.hosts.every(isKnownHost))
        throw new Error(`${path}: invalid artifact receipt for ${id}`);
      managed.set(id, record.hosts);
      imported.add(id);
    }
  }
  return { imported, managed };
}

/** Engine receipts are committed with their pins in a single profile rename. */
export async function artifactReceiptLines(path: string): Promise<string[]> {
  const document = await loadDocument(path);
  if (!document) return [];
  const { artifacts: pins, receipts = {} } = document.toJS();
  // The engine accepts both a bare YAML key and explicit null as no pins.
  const artifacts = pins ?? {};
  if (
    typeof artifacts !== "object" ||
    Array.isArray(artifacts) ||
    !receipts ||
    typeof receipts !== "object" ||
    Array.isArray(receipts)
  ) {
    throw new Error(`${path}: invalid artifact receipts`);
  }
  for (const [id, record] of Object.entries(receipts)) {
    if (
      !Object.hasOwn(artifacts, id) ||
      !record ||
      typeof record !== "object" ||
      Object.keys(record).length !== 2 ||
      !("digest" in record) ||
      record.digest !== artifacts[id] ||
      !("attestation" in record) ||
      (record.attestation !== "verified" && record.attestation !== "none")
    ) {
      throw new Error(`${path}: invalid artifact receipt for ${id}`);
    }
  }
  return Object.keys(artifacts)
    .sort()
    .map(
      (id) =>
        `artifact\t${id}\t${artifacts[id]}\tattestation=${receipts[id]?.attestation ?? "unknown"}`,
    );
}

/** Profile schema identifier, shared with the engine. */
export const PROFILE_API_VERSION = "ai-skills.dev/selection/v1";

/**
 * Locate the profile without touching the filesystem (the engine's rule).
 */
export function defaultProfilePath(env: Record<string, string | undefined>, home: string): string {
  const config = env.XDG_CONFIG_HOME ?? "";
  const base = config !== "" && isAbsolute(config) ? config : join(home, ".config");
  return join(base, "ai-skills", "selection.yaml");
}

/**
 * Delivery mode per host recorded in the profile (empty when absent).
 *
 * @throws {Error} When the profile is malformed or names an unknown host or mode.
 */
export async function readProfileModes(path: string): Promise<Record<string, Mode>> {
  const document = await loadDocument(path);
  if (!document) {
    return {};
  }
  return parseModes(document.get("modes"), path);
}

/**
 * Record `modes` (merged over the existing entries) in the profile,
 * creating it when absent. Other keys keep their parsed values.
 *
 * @throws {Error} When the existing profile is malformed.
 */
export async function writeProfileModes(path: string, modes: Record<string, Mode>): Promise<void> {
  // The whole read-modify-write runs under the profile lock the engine's
  // writer takes too, so concurrent writers never drop each other's keys.
  await withProfileLock(path, async () => {
    const document = (await loadDocument(path)) ?? parseDocument("");
    if (document.contents === null) {
      document.contents = document.createNode({ apiVersion: PROFILE_API_VERSION }) as never;
    }
    const merged = { ...parseModes(document.get("modes"), path), ...modes };
    const sorted = Object.fromEntries(
      Object.entries(merged).sort(([left], [right]) => (left < right ? -1 : 1)),
    );
    document.set("modes", document.createNode(sorted));
    await writeDurable(path, document.toString());
  });
}

/** How long a writer waits for the profile lock before giving up. */
const PROFILE_LOCK_WAIT_MS = 10_000;

/** A lock older than this is left over by a crashed writer and is removed. */
const PROFILE_LOCK_STALE_MS = 60_000;

/*
 * Profile lock protocol, shared with src/ai_skills_engine/install/profile.py:
 *
 * - `<profile>.lock` holds the writer's token while it reads, merges and
 *   writes the profile.
 * - Every change to the lock path (creating it, removing a stale one, the
 *   token-checked release) happens inside `<profile>.lock.guard`, an
 *   exclusively created file held for a few file operations only. Checking
 *   the lock and acting on it is therefore atomic: no successor can take the
 *   lock between a breaker's age check and its unlink, and a release never
 *   removes a lock another writer took after a stale break.
 * - The guard is never taken over: its age cannot show that the holder has
 *   exited (a paused holder may still resume and act). It is held only
 *   around those few operations, never across a writer's callback. If it is
 *   still held when the wait runs out, the writer fails closed with a busy
 *   error naming the guard, so an operator can remove one a crashed process
 *   left behind.
 */

/** Test seams: pause points inside the guarded sections. */
export interface ProfileLockHooks {
  /** Called under the guard after a stale lock was found, before removing it. */
  beforeStaleRemoval?: () => Promise<void>;
}

function newToken(): string {
  return `${process.pid} ${Date.now()} ${Math.random().toString(16).slice(2)}\n`;
}

async function createExclusive(path: string, token: string): Promise<boolean> {
  try {
    const handle = await open(path, "wx");
    try {
      await handle.writeFile(token);
    } finally {
      await handle.close();
    }
    return true;
  } catch (error) {
    if (isCode(error, "EEXIST")) {
      return false;
    }
    throw error;
  }
}

async function ageMs(path: string): Promise<number | null> {
  const info = await stat(path).catch((error: unknown) => {
    if (isCode(error, "ENOENT")) {
      return null;
    }
    throw error;
  });
  return info ? Date.now() - info.mtimeMs : null;
}

async function readToken(path: string): Promise<string | null> {
  return readFile(path, "utf8").catch((error: unknown) => {
    if (isCode(error, "ENOENT")) {
      return null;
    }
    throw error;
  });
}

const pause = (ms: number) => new Promise((settle) => setTimeout(settle, ms));

/**
 * Run `act` holding `<lock>.guard` (one short check-and-act on the lock).
 *
 * @throws {Error} When the guard stays held past `deadline`.
 */
async function underGuard<T>(lock: string, deadline: number, act: () => Promise<T>): Promise<T> {
  const guard = `${lock}.guard`;
  const token = newToken();
  while (!(await createExclusive(guard, token))) {
    if (Date.now() > deadline) {
      throw new Error(
        `${lock} is busy: another writer holds ${guard}. If no ai-skills process is ` +
          `running, a crashed one left it behind; remove ${guard} and retry`,
      );
    }
    await pause(10);
  }
  try {
    return await act();
  } finally {
    if ((await readToken(guard)) === token) {
      await rm(guard, { force: true });
    }
  }
}

/**
 * Run `body` holding `<profile>.lock` under the protocol shared with the
 * engine's `profile_lock`.
 *
 * @throws {Error} When another writer holds the lock for too long.
 */
export async function withProfileLock<T>(
  path: string,
  body: () => Promise<T>,
  hooks: ProfileLockHooks = {},
  options: { waitMs?: number } = {},
): Promise<T> {
  const lock = `${path}.lock`;
  await mkdir(dirname(path), { recursive: true });
  const waitMs = options.waitMs ?? PROFILE_LOCK_WAIT_MS;
  const deadline = Date.now() + waitMs;
  const token = newToken();
  for (;;) {
    const acquired = await underGuard(lock, deadline, async () => {
      let age = await ageMs(lock);
      if (age !== null && age > PROFILE_LOCK_STALE_MS) {
        // A writer that held the lock this long is gone.
        await hooks.beforeStaleRemoval?.();
        await rm(lock, { force: true });
        age = null;
      }
      return age === null && (await createExclusive(lock, token));
    });
    if (acquired) {
      break;
    }
    if (Date.now() > deadline) {
      throw new Error(`${path} is locked by another writer (${lock})`);
    }
    await pause(50);
  }
  try {
    return await body();
  } finally {
    await underGuard(lock, Date.now() + waitMs, async () => {
      // Only this writer's lock: a successor's is never removed.
      if ((await readToken(lock)) === token) {
        await rm(lock, { force: true });
      }
    }).catch(() => undefined);
  }
}

async function loadDocument(path: string): Promise<ReturnType<typeof parseDocument> | null> {
  let text: string;
  try {
    text = decodePolicyText(await readFile(path), path);
  } catch (error) {
    if (isCode(error, "ENOENT")) {
      return null;
    }
    throw error;
  }
  const document = parseDocument(text, { uniqueKeys: true });
  if (document.errors.length > 0) {
    throw new Error(`${path}: ${document.errors[0]!.message}`);
  }
  const value = document.toJS() as unknown;
  if (value !== null && value !== undefined) {
    if (typeof value !== "object" || Array.isArray(value)) {
      throw new Error(`${path}: expected a mapping`);
    }
    if ((value as Record<string, unknown>).apiVersion !== PROFILE_API_VERSION) {
      throw new Error(`${path}: apiVersion must be ${PROFILE_API_VERSION}`);
    }
  }
  return document;
}

function parseModes(raw: unknown, path: string): Record<string, Mode> {
  const value =
    raw && typeof raw === "object" && "toJSON" in raw
      ? (raw as { toJSON(): unknown }).toJSON()
      : raw;
  if (value === null || value === undefined) {
    return {};
  }
  if (typeof value !== "object" || Array.isArray(value)) {
    throw new Error(`${path}: modes must be a mapping of host to delivery mode`);
  }
  const modes: Record<string, Mode> = {};
  for (const [host, mode] of Object.entries(value as Record<string, unknown>)) {
    if (!isKnownHost(host) || !isMode(mode)) {
      throw new Error(`${path}: modes.${host} must name a known host and delivery mode`);
    }
    modes[host] = mode;
  }
  return modes;
}

/** Persisted consumer answers are validated by the shared config editor. */
export async function readConfigRules(path: string): Promise<unknown[]> {
  const value = (await loadDocument(path))?.toJS()?.overrides?.config;
  if (value === undefined) return [];
  if (!Array.isArray(value)) throw new Error("invalid overrides.config");
  return value;
}
