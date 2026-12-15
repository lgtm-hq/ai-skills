import { describe, expect, test } from "bun:test";

import {
  blockHash,
  findMarkerBlock,
  markerConfigKey,
  MarkerBlockTamperedError,
  parseMarkerConfigKey,
  removeMarkerBlock,
  upsertMarkerBlock,
} from "../lib/modes/marker-block.ts";

const HAND_WRITTEN = "# Agents\n\nHand-written guidance.\n\n<!-- a user comment -->\n";

describe("marker blocks", () => {
  test("insert, update and remove preserve every surrounding byte", () => {
    const added = upsertMarkerBlock(HAND_WRITTEN, "lgtm-hq/review", "Use lintro.");
    expect(added.startsWith(HAND_WRITTEN)).toBe(true);
    expect(findMarkerBlock(added, "lgtm-hq/review")?.body).toBe("Use lintro.\n");
    const withTail = `${added}\nUser text after the block.\n`;
    const updated = upsertMarkerBlock(withTail, "lgtm-hq/review", "Use lintro and uv.\n");
    expect(updated.startsWith(HAND_WRITTEN)).toBe(true);
    expect(updated.endsWith("\nUser text after the block.\n")).toBe(true);
    expect(findMarkerBlock(updated, "lgtm-hq/review")?.body).toBe("Use lintro and uv.\n");
    expect(removeMarkerBlock(updated, "lgtm-hq/review")).toBe(
      `${HAND_WRITTEN}\nUser text after the block.\n`,
    );
  });

  test("removing a block restores the exact original, with or without a final newline", () => {
    for (const original of [HAND_WRITTEN, "", "no newline at end", "crlf\r\nfile\r\n"]) {
      const added = upsertMarkerBlock(original, "pkg", "body");
      expect(removeMarkerBlock(added, "pkg")).toBe(original);
    }
    // A file without a final newline gets the block first, so no separator is added.
    expect(upsertMarkerBlock("tail", "pkg", "body").endsWith("tail")).toBe(true);
  });

  test("blocks are keyed by package ID and independent of each other", () => {
    const both = upsertMarkerBlock(upsertMarkerBlock(HAND_WRITTEN, "a", "A"), "b", "B");
    const withoutA = removeMarkerBlock(both, "a");
    expect(findMarkerBlock(withoutA, "a")).toBeNull();
    expect(findMarkerBlock(withoutA, "b")?.body).toBe("B\n");
    expect(removeMarkerBlock(withoutA, "b")).toBe(HAND_WRITTEN);
  });

  test("refuses to update or remove an edited block", () => {
    const added = upsertMarkerBlock(HAND_WRITTEN, "pkg", "original body");
    const edited = added.replace("original body", "edited body");
    expect(() => upsertMarkerBlock(edited, "pkg", "new", "AGENTS.md")).toThrow(
      MarkerBlockTamperedError,
    );
    expect(() => removeMarkerBlock(edited, "pkg", "AGENTS.md")).toThrow("hash mismatch");
    expect(findMarkerBlock(added, "pkg")?.recordedHash).toBe(blockHash("original body\n"));
  });

  test("text after the end marker is never taken with the block", () => {
    const added = upsertMarkerBlock(HAND_WRITTEN, "pkg", "body");
    const appended = added.replace(
      "<<< ai-skills:pkg <<< -->",
      "<<< ai-skills:pkg <<< --> keep me",
    );
    expect(() => removeMarkerBlock(appended, "pkg")).toThrow("does not stand on its own line");
  });

  test("an existing block must match the receipt's hash, not only its own marker", () => {
    const added = upsertMarkerBlock(HAND_WRITTEN, "pkg", "original");
    // Body and marker rewritten together: the marker agrees, the receipt does not.
    const forged = upsertMarkerBlock(added, "pkg", "forged");
    expect(() => removeMarkerBlock(forged, "pkg", "AGENTS.md", blockHash("original\n"))).toThrow(
      MarkerBlockTamperedError,
    );
    expect(removeMarkerBlock(added, "pkg", "AGENTS.md", blockHash("original\n"))).toBe(
      HAND_WRITTEN,
    );
    // A block the receipt does not record is not ours to replace.
    expect(() => upsertMarkerBlock(added, "pkg", "new", "AGENTS.md", null)).toThrow(
      MarkerBlockTamperedError,
    );
  });

  test("extra or orphaned end markers make the block unbalanced", () => {
    const end = "<!-- <<< ai-skills:pkg <<< -->";
    const added = upsertMarkerBlock(HAND_WRITTEN, "pkg", "body");
    expect(() => removeMarkerBlock(`${added}${end}\n`, "pkg")).toThrow("unbalanced end markers");
    expect(() => removeMarkerBlock(`${end}\n${added}`, "pkg")).toThrow("unbalanced end markers");
  });

  test("a body containing this block's marker lines is refused", () => {
    const end = "<!-- <<< ai-skills:pkg <<< -->";
    expect(() => upsertMarkerBlock(HAND_WRITTEN, "pkg", `intro\n${end}\noutro`)).toThrow(
      "contains a marker line",
    );
    const start = upsertMarkerBlock("", "pkg", "x").split("\n")[0]!;
    expect(() => upsertMarkerBlock(HAND_WRITTEN, "pkg", `${start}\nbody`)).toThrow(
      "contains a marker line",
    );
    // A line the parser would take for the end marker is refused too.
    expect(() => upsertMarkerBlock(HAND_WRITTEN, "pkg", `${end} extra`)).toThrow(
      "contains a marker line",
    );
    // Another package's markers are ordinary text in this block.
    const other = upsertMarkerBlock(HAND_WRITTEN, "pkg", "<!-- <<< ai-skills:other <<< -->");
    expect(findMarkerBlock(other, "pkg")?.body).toBe("<!-- <<< ai-skills:other <<< -->\n");
  });

  test("rejects malformed keys and unbalanced markers", () => {
    expect(() => upsertMarkerBlock("", "bad key -->", "x")).toThrow("Invalid marker block key");
    const added = upsertMarkerBlock("", "pkg", "x");
    const noEnd = added.split("\n").slice(0, 2).join("\n");
    expect(() => findMarkerBlock(noEnd, "pkg")).toThrow("no end marker");
    expect(() => findMarkerBlock("<!-- <<< ai-skills:pkg <<< -->\n", "pkg")).toThrow(
      "end marker without a start marker",
    );
    expect(() => findMarkerBlock(`${added}${added}`, "pkg")).toThrow("more than one");
  });

  test("receipt keys name the file and package", () => {
    const key = markerConfigKey("/repo/AGENTS.md", "lgtm-hq/review");
    expect(parseMarkerConfigKey(key)).toEqual({ key: "lgtm-hq/review", path: "/repo/AGENTS.md" });
    expect(parseMarkerConfigKey("other:key")).toBeNull();
  });
});
