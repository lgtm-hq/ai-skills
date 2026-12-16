import { describe, expect, spyOn, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { join } from "node:path";

import { runCli } from "../lib/cli.ts";
import { batchesFromCliOptions } from "../lib/install.ts";
import { parseArguments } from "../lib/options.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import manifest from "../package.json" with { type: "json" };

async function output(args: string[]): Promise<string> {
  const log = spyOn(console, "log").mockImplementation(() => {});
  try {
    await runCli(args);
    expect(log).toHaveBeenCalledTimes(1);
    return String(log.mock.calls[0]![0]);
  } finally {
    log.mockRestore();
  }
}

describe("gateway help and version", () => {
  test("install help lists the delivery mode and scope flags", async () => {
    const help = await output(["install", "--help"]);
    expect(help).toContain("--scope <scope>");
    expect(help).toContain("--mode <mode>");
    expect(help).toContain("native-plugin, user-explode or repo-materialize");
    expect(help).toContain("--allow-marker-block");
    expect(help).toContain("Deprecated: --scope user");
    expect(parseArguments(["install", "--mode", "user-explode", "--help"]).display).toBe("help");
  });

  test.each(["-h", "--help"])(
    "%s explains managed bundles and individual updates",
    async (flag) => {
      for (const args of [[flag], ["install", flag]]) {
        const help = await output(args);
        expect(help).toContain("whole skill bundle");
        expect(help).toContain("Repeat --bundle");
        expect(help).toContain("Alias for --bundle");
        expect(help.indexOf("--bundle <id>")).toBeLessThan(help.indexOf("--skill <id>"));
        expect(help).toContain("npx skills add lgtm-hq/ai-skills --skill <name>");
        expect(help).toContain("unmanaged, updated separately from sk update");
      }
    },
  );

  test.each(["install", "list", "vendors", "update", "remove", "adopt", "doctor", "rollback"])(
    "%s shows command-specific usage without running the command",
    async (command) => {
      const help = await output([command, "--help"]);
      expect(help).toStartWith(`Usage: sk ${command} `);
      if (command !== "install") {
        expect(help).not.toContain("--unmanaged");
      }
    },
  );

  test.each(["-V", "--version"])("%s prints the installed package version", async (flag) => {
    expect(await output([flag])).toBe(manifest.version);
  });

  test("a forwarded option value does not trigger help", () => {
    expect(parseArguments(["--digest", "--help"]).options.engine).toEqual(["--digest", "--help"]);
  });
});

describe("bundle selection", () => {
  test.each(["--bundle", "--skill"])("install keeps every %s ID in order", async (flag) => {
    const args = ["install", flag, "git-pr", flag, "document-skills", flag, "review"];
    const { options } = parseArguments(args);
    expect(options.skills).toEqual(["git-pr", "document-skills", "review"]);
    const batches = await batchesFromCliOptions(options);
    expect(batches.map(({ pluginId, vendor }) => [pluginId, vendor])).toEqual([
      ["git-pr", null],
      ["document-skills", "anthropics"],
      ["review", null],
    ]);
  });

  test("the install dry run plans both requested bundles", async () => {
    const plan = await output([
      "install",
      "--bundle",
      "git-pr",
      "--bundle",
      "review",
      "--dry-run",
      "-y",
      "-a",
      "cursor",
      "-g",
    ]);
    expect(plan).toContain("plan\tgit-pr\tcursor\t");
    expect(plan).toContain("plan\treview\tcursor\t");
  });

  test.each(["--bundle", "--skill"])("%s requires an ID before the next flag", (flag) => {
    expect(() => parseArguments(["install", flag, "--help"])).toThrow("requires a bundle ID");
    expect(() => parseArguments(["install", flag, "-h"])).toThrow("requires a bundle ID");
  });

  test.each(["install", "update", "remove"])("%s preserves selector conflicts", (command) => {
    const args = [command, "--bundle", "git-pr", "--bundle", "review"];
    expect(() => parseArguments([...args, "--skill", "testing"])).toThrow("not both");
    if (command === "install") {
      expect(() => parseArguments([...args, "--vendor", "anthropics"])).toThrow("only one source");
    }
  });

  test.each(["git-pr", "document-skills", "raycast"])(
    "both flags expand %s identically",
    async (id) => {
      const batches = (flag: string) =>
        batchesFromCliOptions(parseArguments(["install", flag, id]).options);
      const primary = await batches("--bundle");
      expect(primary[0]?.pluginId).toBe(id);
      expect(await batches("--skill")).toEqual(primary);
    },
  );

  test.each(["remove", "update"])("%s accepts either spelling for a managed bundle", (command) => {
    const options = (flag: string) => parseArguments([command, flag, "review"]).options;
    expect(options("--bundle").skills).toEqual(["review"]);
    expect(options("--skill")).toEqual(options("--bundle"));
  });

  test.each(["--bundle", "--skill"])("%s rejects a skill with actionable alternatives", (flag) => {
    const result = spawnSync(
      process.execPath,
      [join(PACKAGE_ROOT, "test/fixtures/run-cli.ts"), "install", flag, "commit"],
      {
        encoding: "utf8",
        env: { ...process.env, AI_SKILLS_RUNTIME_ROOT: "" },
      },
    );
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("Unknown bundle: commit");
    expect(result.stderr).toContain('"commit" is an individual skill in bundle "git-pr"');
    expect(result.stderr).toContain("--bundle git-pr");
    expect(result.stderr).toContain("npx skills add lgtm-hq/ai-skills --skill commit");
    expect(result.stderr).toContain("unmanaged, updated separately from sk update");
  });

  test("looks up the actual owner and distinguishes ungrouped skills and typos", async () => {
    const select = (bundle: string) => batchesFromCliOptions({ bundle, vendor: null, skills: [] });
    await expect(select("lint")).rejects.toThrow("Use --bundle review");
    await expect(select("jira")).rejects.toThrow("npx skills add lgtm-hq/ai-skills --skill jira");
    await expect(select("constructor")).rejects.toThrow(/^Unknown bundle: constructor$/);
  });
});
