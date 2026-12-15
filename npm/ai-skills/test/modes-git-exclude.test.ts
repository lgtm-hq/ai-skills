import { describe, expect, test } from "bun:test";

import {
  EXCLUDE_END,
  EXCLUDE_START,
  EXCLUDE_START_SEPARATED,
  excludePattern,
  patternPath,
  readExcludeBlock,
  writeExcludeBlock,
} from "../lib/modes/git-exclude.ts";

const TEMPLATE =
  "# git ls-files --others --exclude-from=.git/info/exclude\n# Lines that start with '#' are comments.\n*.local\n";

describe("exclude block", () => {
  test("appends one managed block and leaves every other byte alone", () => {
    const text = writeExcludeBlock(TEMPLATE, [
      "/.cursor/skills/commit/",
      "/.agents/skills/commit/",
    ]);
    expect(text).toBe(
      `${TEMPLATE}${EXCLUDE_START}\n/.agents/skills/commit/\n/.cursor/skills/commit/\n${EXCLUDE_END}\n`,
    );
    expect(readExcludeBlock(text)?.entries).toEqual([
      "/.agents/skills/commit/",
      "/.cursor/skills/commit/",
    ]);
  });

  test("is idempotent and replaces the block in place", () => {
    const once = writeExcludeBlock(TEMPLATE, ["/a/", "/b/"]);
    expect(writeExcludeBlock(once, ["/b/", "/a/", "/a/"])).toBe(once);
    const withTail = `${once}user-pattern\n`;
    const updated = writeExcludeBlock(withTail, ["/c/"]);
    expect(updated).toBe(`${TEMPLATE}${EXCLUDE_START}\n/c/\n${EXCLUDE_END}\nuser-pattern\n`);
  });

  test("removing every entry restores the original bytes exactly", () => {
    for (const original of [TEMPLATE, "", "no-final-newline", "a\r\nb\r\n"]) {
      const added = writeExcludeBlock(original, ["/x/"]);
      expect(added).not.toBe(original);
      expect(writeExcludeBlock(added, [])).toBe(original);
    }
  });

  test("stays last after a final line without a newline, owning the separator it adds", () => {
    const added = writeExcludeBlock("tail", ["/x/"]);
    expect(added).toBe(`tail\n${EXCLUDE_START_SEPARATED}\n/x/\n${EXCLUDE_END}\n`);
    expect(writeExcludeBlock(added, ["/x/", "/y/"])).toBe(
      `tail\n${EXCLUDE_START_SEPARATED}\n/x/\n/y/\n${EXCLUDE_END}\n`,
    );
    expect(writeExcludeBlock(added, [])).toBe("tail");
  });

  test("a later user negation cannot override the block, because the block comes last", () => {
    const text = writeExcludeBlock("!/generated/", ["/generated/"]);
    expect(text.indexOf("!/generated/")).toBeLessThan(text.indexOf("\n/generated/\n"));
  });

  test("keeps a byte-order mark and refuses a separator marker at the start", () => {
    const bom = "\uFEFF# exclude\n";
    expect(writeExcludeBlock(writeExcludeBlock(bom, ["/x/"]), [])).toBe(bom);
    expect(() => readExcludeBlock(`${EXCLUDE_START_SEPARATED}\n${EXCLUDE_END}\n`)).toThrow(
      "claims a separator",
    );
  });

  test("refuses hand-edited markers rather than guessing", () => {
    expect(() => readExcludeBlock(`${EXCLUDE_START}\n/x/\n`)).toThrow("without an end marker");
    expect(() => readExcludeBlock(`${EXCLUDE_END}\n`)).toThrow("without a start marker");
    const twice = `${EXCLUDE_START}\n${EXCLUDE_END}\n${EXCLUDE_START}\n${EXCLUDE_END}\n`;
    expect(() => writeExcludeBlock(twice, ["/x/"])).toThrow("more than one ai-skills block");
  });

  test("a path with a line break is refused instead of becoming several patterns", () => {
    expect(() => excludePattern("parent\nother/output", true)).toThrow("line break");
    expect(() => excludePattern("dir\r", false)).toThrow("line break");
  });

  test("patterns are anchored, escaped and round-trip to their path", () => {
    expect(excludePattern(".cursor/skills/commit", true)).toBe("/.cursor/skills/commit/");
    expect(excludePattern(".codex/skills/lint", false)).toBe("/.codex/skills/lint");
    const odd = excludePattern("dir/we*ird[1]?", false);
    expect(odd).toBe("/dir/we\\*ird\\[1\\]\\?");
    expect(patternPath(odd)).toBe("dir/we*ird[1]?");
    expect(patternPath("/.cursor/skills/commit/")).toBe(".cursor/skills/commit");
  });
});
