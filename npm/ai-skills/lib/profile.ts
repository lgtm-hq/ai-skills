/**
 * Delivery modes in the machine-local consumer profile (#578, #581).
 *
 * The profile (`~/.config/ai-skills/selection.yaml`, or under an absolute
 * `$XDG_CONFIG_HOME`) belongs to the engine: pins, excludes and denies are
 * written by `src/ai_skills_engine/install/profile.py`. The gateway reads and
 * writes only its `modes:` mapping (host ID to delivery mode) and keeps every
 * other key exactly as parsed.
 */
import { readFile } from "node:fs/promises";
import { isAbsolute, join } from "node:path";
import { parseDocument } from "yaml";

import { isKnownHost } from "./adapters/hosts.ts";
import type { Mode } from "./adapters/types.ts";
import { isCode, writeDurable } from "./journal/durable.ts";
import { isMode } from "./modes/plan.ts";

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
}

async function loadDocument(path: string): Promise<ReturnType<typeof parseDocument> | null> {
  let text: string;
  try {
    text = await readFile(path, "utf8");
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
