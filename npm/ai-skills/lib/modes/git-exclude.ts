/**
 * The managed block the gateway keeps in a repository's exclude file.
 *
 * `repo-materialize` output is hidden from git by listing each created path
 * between two marker lines. Every byte outside the block is preserved: the
 * block is replaced in place, appended to a file that ends with a newline,
 * or put first in one that does not, so removing it restores the file exactly.
 */

/** First line of the managed block. */
export const EXCLUDE_START = "# >>> ai-skills (managed; do not edit) >>>";

/** Last line of the managed block. */
export const EXCLUDE_END = "# <<< ai-skills <<<";

/** The managed block's place in an exclude file. */
export interface ExcludeBlock {
  /** Patterns between the markers, in file order. */
  entries: string[];
  /** Byte offset where the start marker line begins. */
  start: number;
  /** Byte offset just past the end marker line (and its newline). */
  end: number;
}

/**
 * Locate the managed block.
 *
 * @returns The block, or null when the file has none.
 * @throws {Error} When the markers are unbalanced or repeated (the block was
 *   edited by hand); the gateway never guesses which lines it owns.
 */
export function readExcludeBlock(text: string): ExcludeBlock | null {
  let start: number | null = null;
  let block: ExcludeBlock | null = null;
  const entries: string[] = [];
  let offset = 0;
  for (const raw of text.split("\n")) {
    const lineStart = offset;
    offset += raw.length + 1;
    const line = raw.endsWith("\r") ? raw.slice(0, -1) : raw;
    if (line === EXCLUDE_START) {
      if (start !== null || block !== null) {
        throw new Error("the exclude file has more than one ai-skills block");
      }
      start = lineStart;
    } else if (line === EXCLUDE_END) {
      if (start === null) {
        throw new Error("the exclude file has an ai-skills end marker without a start marker");
      }
      block = { end: Math.min(offset, text.length), entries: [...entries], start };
      start = null;
    } else if (start !== null && line !== "") {
      entries.push(line);
    }
  }
  if (start !== null) {
    throw new Error("the exclude file has an ai-skills start marker without an end marker");
  }
  return block;
}

/**
 * Exclude text with the managed block holding exactly `entries`.
 *
 * Entries are de-duplicated and sorted so the block is idempotent. With no
 * entries the block is removed and the surrounding bytes are left as they were.
 *
 * @throws {Error} When the existing block is malformed (see `readExcludeBlock`).
 */
export function writeExcludeBlock(text: string, entries: readonly string[]): string {
  const block = readExcludeBlock(text);
  const lines = [...new Set(entries)].sort(compare);
  const rendered =
    lines.length === 0 ? "" : `${[EXCLUDE_START, ...lines, EXCLUDE_END].join("\n")}\n`;
  if (block) {
    return text.slice(0, block.start) + rendered + text.slice(block.end);
  }
  if (rendered === "") {
    return text;
  }
  // Appending after a final line without a newline would need a separator
  // byte that removal could not tell apart from the user's; go first instead.
  return text === "" || text.endsWith("\n") ? text + rendered : rendered + text;
}

/**
 * Exclude pattern for one path relative to the work tree root.
 *
 * The pattern is anchored (leading `/`), glob characters are escaped, and a
 * directory gets a trailing `/` so it never matches a same-named file.
 */
export function excludePattern(relativePosix: string, directory: boolean): string {
  const escaped = relativePosix
    .split("/")
    .map((segment) => segment.replace(/[\\*?[\]]/g, (char) => `\\${char}`))
    .join("/")
    .replace(/ $/, "\\ ");
  return `/${escaped}${directory ? "/" : ""}`;
}

/**
 * Path (relative to the work tree, POSIX) an `excludePattern` names.
 */
export function patternPath(pattern: string): string {
  return pattern.replace(/^\//, "").replace(/\/$/, "").replace(/\\(.)/g, "$1");
}

function compare(left: string, right: string): number {
  if (left < right) {
    return -1;
  }
  return left > right ? 1 : 0;
}
