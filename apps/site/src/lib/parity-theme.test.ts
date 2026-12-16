import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { flavorStylesheet } from "../../scripts/build-theme";
import { buildParityMatrix, columnKey, type Evidence } from "./parity";
import {
  contrast,
  readableInk,
  readTurboTokens,
  SITE_THEMES,
  siteTokens,
  TEXT_CONTRAST,
  themeStylesheet,
} from "./theme-tokens";

const record = (role: string, scope: string, mode: string, state: string): Evidence => ({
  host: "h",
  interface: "cli",
  role,
  scope,
  mode,
  state,
});

describe("parity matrix", () => {
  it("derives columns from the evidence directory", () => {
    expect(columnKey("codex/skill-user-native-plugin")).toBe("codex");
    expect(columnKey("cursor/ide/none/skill-user-native-plugin")).toBe("cursor/ide/none");
  });

  it("orders roles, scopes and modes and counts states per host", () => {
    const matrix = buildParityMatrix([
      { id: "codex/a", data: record("workflow", "project", "repo-materialize", "supported") },
      { id: "codex/b", data: record("skill", "project", "native-plugin", "partial") },
      { id: "codex/c", data: record("skill", "user", "repo-materialize", "unverified") },
      { id: "claude-code/d", data: record("skill", "user", "repo-materialize", "supported") },
      { id: "unknown-host/e", data: record("skill", "user", "repo-materialize", "supported") },
    ]);
    expect(matrix.roles.map((role) => role.role)).toEqual(["skill", "workflow"]);
    expect(matrix.roles[0]?.rows.map((row) => `${row.scope}/${row.mode}`)).toEqual([
      "user/repo-materialize",
      "project/native-plugin",
    ]);
    expect(matrix.roles[0]?.rows[0]?.cells.slice(0, 2)).toEqual(["supported", "unverified"]);
    expect(matrix.totals.supported?.slice(0, 2)).toEqual([1, 1]);
  });

  it("rejects duplicate cells and unknown states", () => {
    const cell = record("skill", "user", "native-plugin", "supported");
    expect(() =>
      buildParityMatrix([
        { id: "codex/a", data: cell },
        { id: "codex/b", data: cell },
      ]),
    ).toThrow(/duplicate/);
    expect(() => buildParityMatrix([{ id: "codex/a", data: { ...cell, state: "great" } }])).toThrow(
      /unknown parity state/,
    );
  });
});

describe("theme contrast", () => {
  it("implements the WCAG reference ratio and keeps passing ink", () => {
    expect(contrast("#000000", "#ffffff")).toBe(21);
    expect(readableInk("#222222", ["#ffffff"])).toBe("#222222");
    const fixed = readableInk("#9a6700", ["#f6f8fa", "#ffffff"]);
    expect(contrast(fixed, "#f6f8fa")).toBeGreaterThanOrEqual(TEXT_CONTRAST);
  });

  for (const theme of SITE_THEMES) {
    it(`${theme.id}: every site text token reaches its contrast target`, () => {
      const turbo = readTurboTokens(readFileSync(flavorStylesheet(theme.id), "utf8"));
      const { pairs } = siteTokens(turbo);
      expect(pairs.length).toBeGreaterThan(20);
      for (const pair of pairs) {
        expect(
          contrast(pair.foreground, pair.background),
          `${theme.id} --site-${pair.token} on ${pair.background}`,
        ).toBeGreaterThanOrEqual(pair.minimum);
      }
    });
  }

  it("emits light, explicit dark and system dark blocks", () => {
    const read = (id: string) => readTurboTokens(readFileSync(flavorStylesheet(id), "utf8"));
    const css = themeStylesheet({ light: read("github-light"), dark: read("catppuccin-mocha") });
    expect(css).toContain(":root[data-theme='github-light']");
    expect(css).toContain(":root[data-theme='catppuccin-mocha']");
    expect(css).toContain(":root:not([data-theme])");
    expect(css).not.toMatch(/@import|https?:\/\//);
  });
});
