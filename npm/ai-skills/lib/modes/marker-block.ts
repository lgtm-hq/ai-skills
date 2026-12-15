/**
 * Managed marker blocks in shared single files (`AGENTS.md`, `CLAUDE.md`).
 *
 * A block is keyed by package ID and records the sha256 of its body in its
 * start marker, so an edited block is detected and never overwritten or
 * removed. The file itself is never owned: every byte outside the block is
 * preserved, and removing the block restores the file exactly.
 */
import { createHash } from "node:crypto";

/** Package IDs and similar keys; nothing that could close a comment. */
const KEY = /^[a-z0-9]+(?:[-./:][a-z0-9]+)*$/;

/** A block was edited after the gateway wrote it. */
export class MarkerBlockTamperedError extends Error {
  readonly path: string;

  constructor(path: string, key: string) {
    super(
      `Refusing to change the ai-skills block for ${key} in ${path}: its content was ` +
        "edited since it was written (hash mismatch). Restore it or remove the block by hand.",
    );
    this.name = "MarkerBlockTamperedError";
    this.path = path;
  }
}

/** One block's place in a file. */
export interface MarkerBlock {
  /** Byte offset where the start marker line begins. */
  start: number;
  /** Byte offset just past the end marker line (and its newline). */
  end: number;
  body: string;
  /** Hash recorded in the start marker. */
  recordedHash: string;
}

/**
 * sha256 of a block body, hex.
 */
export function blockHash(body: string): string {
  return createHash("sha256").update(body).digest("hex");
}

/**
 * Body as a block stores it: a non-empty body always ends with a newline so
 * the end marker starts its own line.
 */
export function markerBody(body: string): string {
  return body.endsWith("\n") || body === "" ? body : `${body}\n`;
}

/** Receipt `configKeys` prefix for marker blocks. */
export const MARKER_KEY_PREFIX = "marker:";

/**
 * Receipt key owning one package's block in one file.
 */
export function markerConfigKey(path: string, key: string): string {
  return `${MARKER_KEY_PREFIX}${path}#${key}`;
}

/**
 * File and package of a marker-block receipt key, or null for other keys.
 */
export function parseMarkerConfigKey(configKey: string): { path: string; key: string } | null {
  if (!configKey.startsWith(MARKER_KEY_PREFIX)) {
    return null;
  }
  const rest = configKey.slice(MARKER_KEY_PREFIX.length);
  const at = rest.lastIndexOf("#");
  return at <= 0 ? null : { key: rest.slice(at + 1), path: rest.slice(0, at) };
}

/**
 * Receipt keys after a change, with each shared file's creation provenance
 * kept: when the gateway created a file and the block that recorded it goes
 * (its package removed or its block retired), the blocks still in that file
 * inherit the fact, so the last one out still removes the generated file.
 * A file that existed before any block never gains it.
 */
export function carryCreated<T extends { created?: true }>(
  before: Readonly<Record<string, T>>,
  after: Readonly<Record<string, T>>,
): Record<string, T> {
  const created = new Set(
    Object.entries(before).flatMap(([key, value]) => {
      const block = parseMarkerConfigKey(key);
      return block && value.created ? [block.path] : [];
    }),
  );
  const result = { ...after };
  for (const path of created) {
    const keys = Object.keys(result).filter((key) => parseMarkerConfigKey(key)?.path === path);
    if (keys.length > 0 && !keys.some((key) => result[key]!.created)) {
      for (const key of keys) {
        result[key] = { ...result[key]!, created: true };
      }
    }
  }
  return result;
}

/**
 * Locate the block for `key`.
 *
 * @returns The block, or null when the file has none for this key.
 * @throws {Error} When the key is malformed or its markers are unbalanced or repeated.
 */
export function findMarkerBlock(text: string, key: string): MarkerBlock | null {
  assertKey(key);
  const open = `<!-- >>> ai-skills:${key} sha256:`;
  const close = endMarker(key);
  const first = lineIndexOf(text, open, 0);
  if (first === -1) {
    if (lineIndexOf(text, close, 0) !== -1) {
      throw new Error(`the ai-skills block for ${key} has an end marker without a start marker`);
    }
    return null;
  }
  if (lineIndexOf(text, open, first + 1) !== -1) {
    throw new Error(`the file has more than one ai-skills block for ${key}`);
  }
  const closes = lineIndices(text, close);
  if (closes.length > 1 || (closes.length === 1 && closes[0]! < first)) {
    throw new Error(`the ai-skills block for ${key} has unbalanced end markers`);
  }
  const startLineEnd = text.indexOf("\n", first);
  if (startLineEnd === -1) {
    throw new Error(`the ai-skills block for ${key} has no end marker`);
  }
  const header = text.slice(first, startLineEnd);
  const match =
    /^<!-- >>> ai-skills:\S+ sha256:([0-9a-f]{64}) \(managed; do not edit\) >>> -->\r?$/.exec(
      header,
    );
  if (!match) {
    throw new Error(`the ai-skills start marker for ${key} is malformed`);
  }
  const closeAt = lineIndexOf(text, close, startLineEnd + 1);
  if (closeAt === -1) {
    throw new Error(`the ai-skills block for ${key} has no end marker`);
  }
  const closeLineEnd = text.indexOf("\n", closeAt);
  const closeLine = text.slice(closeAt, closeLineEnd === -1 ? text.length : closeLineEnd);
  if (closeLine.replace(/\r$/, "") !== close) {
    // Text after the end marker is the user's; never take it with the block.
    throw new Error(`the ai-skills end marker for ${key} does not stand on its own line`);
  }
  return {
    body: text.slice(startLineEnd + 1, closeAt),
    end: closeLineEnd === -1 ? text.length : closeLineEnd + 1,
    recordedHash: match[1]!,
    start: first,
  };
}

/**
 * File text with the block for `key` holding `body`.
 *
 * An existing block is replaced in place after its hash is checked; a new one
 * is appended to a file that ends with a newline (or is empty) and put first
 * in one that does not, so no separator byte is ever added outside the block.
 *
 * `expected` is the hash the receipt recorded for this block: an existing
 * block must match it as well as its own marker (so rewriting the body and
 * the marker together is still detected), and `null` means the receipt owns
 * no such block, so an existing one is refused. Omitted, only the marker
 * hash is checked.
 *
 * @throws {MarkerBlockTamperedError} When the existing block was edited or is not ours.
 */
export function upsertMarkerBlock(
  text: string,
  key: string,
  body: string,
  path = "file",
  expected?: string | null,
): string {
  const block = findMarkerBlock(text, key);
  const normalized = markerBody(body);
  const open = `<!-- >>> ai-skills:${key} sha256:`;
  const reserved = normalized
    .split("\n")
    // Any line the parser would take for a delimiter (it matches prefixes).
    .find((line) => line.startsWith(open) || line.startsWith(endMarker(key)));
  if (reserved !== undefined) {
    // The block could not be found again (or would look tampered with).
    throw new Error(
      `The ai-skills block body for ${key} contains a marker line (${reserved.trim()}); ` +
        "remove it from the generated content",
    );
  }
  const rendered = `${startMarker(key, normalized)}\n${normalized}${endMarker(key)}\n`;
  if (block) {
    assertIntact(block, path, key, expected);
    return text.slice(0, block.start) + rendered + text.slice(block.end);
  }
  return text === "" || text.endsWith("\n") ? text + rendered : rendered + text;
}

/**
 * File text without the block for `key` (unchanged when there is none).
 *
 * @throws {MarkerBlockTamperedError} When the block was edited or is not ours
 *   (see `upsertMarkerBlock` for `expected`).
 */
export function removeMarkerBlock(
  text: string,
  key: string,
  path = "file",
  expected?: string | null,
): string {
  const block = findMarkerBlock(text, key);
  if (!block) {
    return text;
  }
  assertIntact(block, path, key, expected);
  return text.slice(0, block.start) + text.slice(block.end);
}

function assertIntact(
  block: MarkerBlock,
  path: string,
  key: string,
  expected: string | null | undefined,
): void {
  const actual = blockHash(block.body);
  if (
    actual !== block.recordedHash ||
    (expected !== undefined && (expected === null || actual !== expected))
  ) {
    throw new MarkerBlockTamperedError(path, key);
  }
}

function startMarker(key: string, body: string): string {
  return `<!-- >>> ai-skills:${key} sha256:${blockHash(body)} (managed; do not edit) >>> -->`;
}

function endMarker(key: string): string {
  return `<!-- <<< ai-skills:${key} <<< -->`;
}

function assertKey(key: string): void {
  if (!KEY.test(key)) {
    throw new Error(`Invalid marker block key ${JSON.stringify(key)}`);
  }
}

/**
 * Every offset where `needle` starts a line.
 */
function lineIndices(text: string, needle: string): number[] {
  const found: number[] = [];
  for (let at = lineIndexOf(text, needle, 0); at !== -1; at = lineIndexOf(text, needle, at + 1)) {
    found.push(at);
  }
  return found;
}

/**
 * Offset of `needle` where it starts a line, searching from `from`, or -1.
 */
function lineIndexOf(text: string, needle: string, from: number): number {
  let at = text.indexOf(needle, from);
  while (at !== -1 && at > 0 && text[at - 1] !== "\n") {
    at = text.indexOf(needle, at + 1);
  }
  return at;
}
