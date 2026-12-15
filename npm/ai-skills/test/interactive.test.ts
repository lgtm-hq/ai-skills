import { describe, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import {
  batchesFromCart,
  batchesFromCliOptions,
  buildPluginChecklist,
  buildVendorSkillPicker,
  cartPluginCount,
  completeInteractively,
  formatVendorGroupHeading,
  installInteractively,
  partitionPluginSelection,
  vendorDisplayLabel,
  vendorSkillGroupKey,
} from "../lib/install.ts";
import manifest from "../package.json" with { type: "json" };
import { KNOWN_AGENTS } from "../lib/ui.ts";
import bundleCatalog from "../data/bundles.json" with { type: "json" };

const reviewSkills = bundleCatalog.groups.review.skills;

/**
 * Build a scripted UI that returns canned answers in order.
 */
function scriptedUi(
  answers: Array<string | string[] | boolean | symbol>,
): ReturnType<typeof import("../lib/ui.ts").createClackUi> {
  const queue = [...answers];
  const next = () => {
    if (queue.length === 0) {
      throw new Error("Unexpected prompt");
    }
    return queue.shift();
  };
  return {
    intro() {},
    outro() {},
    note() {},
    isCancel: (value) => value === Symbol.for("clack:cancel"),
    async select() {
      return next() as string | symbol;
    },
    async multiselect() {
      return next() as string[] | symbol;
    },
    async groupMultiselect() {
      return next() as string[] | symbol;
    },
    async confirm() {
      return next() as boolean | symbol;
    },
  };
}

/**
 * Wizard dependencies that disable network checks and read no real lockfile.
 */
const missingLockRead = async (): Promise<never> => {
  throw Object.assign(new Error("no lockfile"), { code: "ENOENT" });
};

const offlineDependencies = {
  env: { AI_SKILLS_NO_UPDATE_CHECK: "1" },
  lockEnvironment: {
    cwd: "/nonexistent",
    home: "/nonexistent",
    read: missingLockRead,
  },
};

const blankOptions = {
  agents: [],
  bundle: null,
  copy: false,
  global: false,
  onConflict: null,
  project: false,
  skills: [],
  vendor: null,
  yes: false,
};

describe("vendorDisplayLabel", () => {
  test("uses displayRef when present and defaults to latest", () => {
    expect(vendorDisplayLabel({ repo: "mattpocock/skills", displayRef: "latest" })).toBe(
      "mattpocock/skills @ latest",
    );
    expect(vendorDisplayLabel({ repo: "owner/repo", displayRef: "v1.1.0" })).toBe(
      "owner/repo @ v1.1.0",
    );
    expect(vendorDisplayLabel({ repo: "owner/repo" })).toBe("owner/repo @ latest");
  });

  test("ignores non-string displayRef values", () => {
    expect(vendorDisplayLabel({ repo: "owner/repo", displayRef: true })).toBe(
      "owner/repo @ latest",
    );
  });

  test("treats whitespace-only displayRef as absent", () => {
    expect(vendorDisplayLabel({ repo: "owner/repo", displayRef: "   " })).toBe(
      "owner/repo @ latest",
    );
  });
});

describe("vendorSkillGroupKey", () => {
  test("groups nested skills under a literal skillRoot", () => {
    expect(vendorSkillGroupKey("skills/engineering/tdd", ["skills"])).toBe("engineering");
    expect(vendorSkillGroupKey("skills/in-progress/wizard", ["skills"])).toBe("in-progress");
  });

  test("leaves skills sitting directly under a literal root uncategorized", () => {
    expect(vendorSkillGroupKey("skills/pdf", ["skills"])).toBeNull();
  });

  test("uses wildcard captures from skillRoots as the group", () => {
    expect(
      vendorSkillGroupKey("plugins/plugin-dev/skills/hook-development", ["plugins/*/skills"]),
    ).toBe("plugin-dev");
    expect(
      vendorSkillGroupKey("plugins/frontend-design/skills/frontend-design", ["plugins/*/skills"]),
    ).toBe("frontend-design");
  });
});

describe("buildVendorSkillPicker", () => {
  test("stays flat when every skill is directly under the root", () => {
    const picker = buildVendorSkillPicker(
      [
        { name: "pdf", path: "skills/pdf" },
        { name: "docx", path: "skills/docx" },
      ],
      ["skills"],
    );
    expect(picker).toEqual({
      mode: "flat",
      options: [
        { value: "pdf", label: "pdf" },
        { value: "docx", label: "docx" },
      ],
    });
  });

  test("groups nested vendor folders for groupMultiselect", () => {
    const picker = buildVendorSkillPicker(
      [
        { name: "tdd", path: "skills/engineering/tdd" },
        { name: "grill-me", path: "skills/productivity/grill-me" },
        { name: "qa", path: "skills/deprecated/qa" },
      ],
      ["skills"],
    );
    expect(picker.mode).toBe("grouped");
    expect(picker.options).toEqual({
      Deprecated: [{ value: "qa", label: "qa" }],
      Engineering: [{ value: "tdd", label: "tdd" }],
      Productivity: [{ value: "grill-me", label: "grill-me" }],
    });
  });

  test("groups claude-code skills by plugin folder", () => {
    const picker = buildVendorSkillPicker(
      [
        {
          name: "hook-development",
          path: "plugins/plugin-dev/skills/hook-development",
        },
        {
          name: "skill-development",
          path: "plugins/plugin-dev/skills/skill-development",
        },
        {
          name: "frontend-design",
          path: "plugins/frontend-design/skills/frontend-design",
        },
      ],
      ["plugins/*/skills"],
    );
    expect(picker.mode).toBe("grouped");
    expect(picker.options).toEqual({
      "Frontend Design": [{ value: "frontend-design", label: "frontend-design" }],
      "Plugin Dev": [
        { value: "hook-development", label: "hook-development" },
        { value: "skill-development", label: "skill-development" },
      ],
    });
  });

  test("puts uncategorized skills under Other when mixed with groups", () => {
    const picker = buildVendorSkillPicker(
      [
        { name: "tdd", path: "skills/engineering/tdd" },
        { name: "orphan", path: "skills/orphan" },
      ],
      ["skills"],
    );
    expect(picker.mode).toBe("grouped");
    expect(picker.options).toEqual({
      Engineering: [{ value: "tdd", label: "tdd" }],
      Other: [{ value: "orphan", label: "orphan" }],
    });
  });

  test("title-cases path-derived headings", () => {
    expect(formatVendorGroupHeading("in-progress")).toBe("In Progress");
    expect(formatVendorGroupHeading("plugin-dev")).toBe("Plugin Dev");
  });

  test("disambiguates title-cased headings that would collide", () => {
    const picker = buildVendorSkillPicker(
      [
        { name: "a", path: "skills/plugin-dev/a" },
        { name: "b", path: "skills/plugin_dev/b" },
        { name: "c", path: "skills/other/c" },
        { name: "orphan", path: "skills/orphan" },
      ],
      ["skills"],
    );
    expect(picker.mode).toBe("grouped");
    expect(Object.keys(picker.options).sort()).toEqual([
      "Other",
      "Other (other)",
      "Plugin Dev",
      "Plugin Dev (plugin_dev)",
    ]);
  });
});

describe("cart helpers", () => {
  test("counts plugins and expands first-party batches", async () => {
    const cart = {
      firstParty: ["review"],
      vendors: [],
    };
    expect(cartPluginCount(cart)).toBe(1);
    expect(partitionPluginSelection(["review", "vendor:anthropics"])).toEqual({
      firstParty: ["review"],
      vendors: ["anthropics"],
    });
    const batches = await batchesFromCart(cart);
    expect(batches).toEqual([
      {
        pluginId: "review",
        vendor: null,
        skills: reviewSkills,
      },
    ]);
  });

  test("expands a vendor plugin from CLI options", async () => {
    await expect(
      batchesFromCliOptions({
        vendor: "anthropics",
        skills: ["pdf"],
        bundle: null,
      }),
    ).rejects.toThrow(/whole bundles/);
    const batches = await batchesFromCliOptions({
      vendor: "anthropics",
      skills: [],
      bundle: null,
    });
    expect(batches.map((batch) => batch.pluginId)).toEqual([
      "document-skills",
      "example-skills",
      "claude-api",
    ]);
    expect(batches[0]).toMatchObject({
      pluginId: "document-skills",
      vendor: "anthropics",
    });
    expect(batches[0]?.skills).toEqual(["docx", "pdf", "pptx", "xlsx"]);
  });

  test("installInteractively passes baked plugin id as bundle for vendor batches", async () => {
    const calls: Array<{ bundle: string | null; vendor: string | null; skills: string[] }> = [];
    await installInteractively(
      {
        ...blankOptions,
        agents: ["cursor"],
        copy: true,
        global: true,
        vendor: "anthropics",
      },
      scriptedUi([]),
      {
        ...offlineDependencies,
        install: async (options) => {
          calls.push({
            bundle: options.bundle,
            vendor: options.vendor,
            skills: options.skills,
          });
          return { alreadyPresent: 0, installed: 1, repaired: 0 };
        },
      },
    );
    expect(calls.map((call) => call.bundle)).toEqual([
      "document-skills",
      "example-skills",
      "claude-api",
    ]);
    expect(calls.every((call) => call.vendor === "anthropics")).toBe(true);
  });

  test("expands a baked plugin id from --skill", async () => {
    const [batch] = await batchesFromCliOptions({
      vendor: null,
      skills: ["document-skills"],
      bundle: null,
    });
    expect(batch).toEqual({
      pluginId: "document-skills",
      vendor: "anthropics",
      skills: ["docx", "pdf", "pptx", "xlsx"],
    });
  });

  test("lists first-party and baked vendor plugins on one checklist", async () => {
    const { loadBundles, loadVendors } = await import("../lib/catalog.ts");
    const bundles = await loadBundles();
    const vendors = await loadVendors();
    const options = await buildPluginChecklist(bundles, vendors, {
      driftedVendors: new Set(["davidondrej"]),
    });
    expect(options.some((option) => option.value === "review")).toBe(true);
    expect(options.find((option) => option.value === "review")?.label).toContain(
      `${reviewSkills.length} skills`,
    );
    expect(options.some((option) => option.value === "document-skills")).toBe(true);
    expect(options.find((option) => option.value === "document-skills")?.label).toContain(
      "[baked from vendor 'anthropics']",
    );
    expect(options.find((option) => option.value === "davidondrej-skills")?.label).toContain(
      "newer commits",
    );
  });
});

describe("completeInteractively", () => {
  test("hides unbacked first-party bundles and explains the single-skill alternative", async () => {
    const ui = scriptedUi([["document-skills"], ["cursor"], "global", false]);
    const messages: string[] = [];
    ui.intro = (text) => messages.push(text);
    ui.note = (text) => messages.push(text);
    const prompt = ui.multiselect;
    ui.multiselect = async (input) => {
      if (!input.message.includes("agents")) {
        expect(messages.join(" ")).toContain("first-party bundles need an ai-skills checkout");
        expect(messages.join(" ")).toContain("--unmanaged");
        messages.push(input.message);
        expect(input.message).toContain("unmanaged, updated separately from sk update");
        expect(input.message).toContain("whole skill bundles");
        expect(input.message).toContain("--bundle <id>");
        const ids = input.options.map((choice) => choice.value);
        expect(ids).not.toContain("review");
        expect(ids).toContain("document-skills");
      }
      return prompt(input);
    };
    await completeInteractively({ ...blankOptions }, ui, {
      ...offlineDependencies,
      sourceRoot: null,
    });
    expect(messages[0]).toContain(manifest.version);
    expect(messages.join(" ")).toContain("npx skills add lgtm-hq/ai-skills --skill <name>");
  });

  test("offers --unmanaged when no local bundles are available", async () => {
    const previous = process.env.AI_SKILLS_PLUGINS_BAKED;
    process.env.AI_SKILLS_PLUGINS_BAKED = "/nonexistent";
    try {
      await expect(
        completeInteractively({ ...blankOptions }, scriptedUi([]), {
          ...offlineDependencies,
          sourceRoot: null,
        }),
      ).rejects.toThrow(/No skill bundles available.*--unmanaged/);
    } finally {
      if (previous === undefined) {
        delete process.env.AI_SKILLS_PLUGINS_BAKED;
      } else {
        process.env.AI_SKILLS_PLUGINS_BAKED = previous;
      }
    }
  });

  test("rejects a named bundle before agent prompts unless explicitly unmanaged", async () => {
    const dependencies = { ...offlineDependencies, sourceRoot: null };
    await expect(
      completeInteractively({ ...blankOptions, bundle: "review" }, scriptedUi([]), dependencies),
    ).rejects.toThrow('No local artifact for "review"');
    const result = await completeInteractively(
      { ...blankOptions, bundle: "review", unmanaged: true },
      scriptedUi([["cursor"], "global", false]),
      dependencies,
    );
    expect(result.installBatches[0]?.skills).toEqual(reviewSkills);
  });

  test("rejects a named baked vendor bundle missing SKILL.md before agent prompts unless unmanaged", async () => {
    const bakedRoot = mkdtempSync(join(tmpdir(), "ai-skills-baked-missing-"));
    const previous = process.env.AI_SKILLS_PLUGINS_BAKED;
    try {
      mkdirSync(join(bakedRoot, ".claude-plugin"), { recursive: true });
      mkdirSync(join(bakedRoot, "broken-baked", "skills", "broken-skill"), { recursive: true });
      writeFileSync(
        join(bakedRoot, ".claude-plugin", "marketplace.json"),
        JSON.stringify({
          plugins: [{ name: "broken-baked", version: "1.0.0", description: "Broken baked bundle" }],
        }),
      );
      writeFileSync(
        join(bakedRoot, "BAKE.json"),
        JSON.stringify({
          vendors: [
            {
              id: "anthropics",
              repo: "anthropics/skills",
              sha: "0000000",
              plugins: [{ id: "broken-baked" }],
            },
          ],
        }),
      );
      process.env.AI_SKILLS_PLUGINS_BAKED = bakedRoot;

      await expect(
        completeInteractively(
          { ...blankOptions, bundle: "broken-baked" },
          scriptedUi([]),
          offlineDependencies,
        ),
      ).rejects.toThrow('No local artifact for "broken-baked"');

      const result = await completeInteractively(
        { ...blankOptions, bundle: "broken-baked", unmanaged: true },
        scriptedUi([["cursor"], "global", false]),
        offlineDependencies,
      );
      expect(result.installBatches[0]?.pluginId).toBe("broken-baked");
      expect(result.installBatches[0]?.skills).toEqual(["broken-skill"]);
    } finally {
      if (previous === undefined) {
        delete process.env.AI_SKILLS_PLUGINS_BAKED;
      } else {
        process.env.AI_SKILLS_PLUGINS_BAKED = previous;
      }
      rmSync(bakedRoot, { recursive: true, force: true });
    }
  });

  test("honors CLI vendor plugin without opening the checklist", async () => {
    const options = await completeInteractively(
      { ...blankOptions, vendor: "anthropics" },
      scriptedUi([["cursor"], "global", false]),
      offlineDependencies,
    );

    expect(options.installBatches[0]?.pluginId).toBe("document-skills");
    expect(options.installBatches[0]?.vendor).toBe("anthropics");
    expect(options.installBatches.map((batch) => batch.pluginId)).toEqual([
      "document-skills",
      "example-skills",
      "claude-api",
    ]);
    expect(options.vendor).toBeNull();
    expect(options.skills).toEqual([]);
    expect(options.agents).toEqual(["cursor"]);
  });

  test("selects first-party plugins then proceeds with defaults", async () => {
    const options = await completeInteractively(
      { ...blankOptions },
      scriptedUi([["review"], KNOWN_AGENTS.map((agent) => agent.value), "global", false]),
      offlineDependencies,
    );

    expect(options.bundle).toBeNull();
    expect(options.vendor).toBeNull();
    expect(options.installBatches).toEqual([
      {
        pluginId: "review",
        vendor: null,
        skills: reviewSkills,
      },
    ]);
    expect(options.agents).toEqual(["claude-code", "cursor", "codex", "copilot"]);
    expect(options.global).toBe(true);
    expect(options.copy).toBe(false);
    expect(options.onConflict).toBe("overwrite");
  });

  test("selects first-party and vendor plugins on one checklist", async () => {
    const options = await completeInteractively(
      { ...blankOptions },
      scriptedUi([
        ["review", "document-skills"],
        KNOWN_AGENTS.map((agent) => agent.value),
        "global",
        false,
      ]),
      offlineDependencies,
    );

    expect(options.installBatches[0]).toEqual({
      pluginId: "review",
      vendor: null,
      skills: reviewSkills,
    });
    expect(options.installBatches[1]?.pluginId).toBe("document-skills");
    expect(options.installBatches[1]?.vendor).toBe("anthropics");
    expect(options.installBatches[1]?.skills).toEqual(["docx", "pdf", "pptx", "xlsx"]);
  });

  test("empty plugin selection cancels", async () => {
    await expect(
      completeInteractively({ ...blankOptions }, scriptedUi([[]]), offlineDependencies),
    ).rejects.toThrow("Install cancelled");
  });

  test("cancel from the plugin checklist aborts", async () => {
    await expect(
      completeInteractively(
        { ...blankOptions },
        scriptedUi([Symbol.for("clack:cancel")]),
        offlineDependencies,
      ),
    ).rejects.toThrow("Install cancelled");
  });

  test("offers copy only when advanced options are enabled", async () => {
    const options = await completeInteractively(
      { ...blankOptions },
      scriptedUi([["git-pr"], ["cursor"], "global", true, true]),
      offlineDependencies,
    );

    expect(options.copy).toBe(true);
    expect(options.installBatches[0]?.pluginId).toBe("git-pr");
  });
});
