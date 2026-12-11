import { describe, expect, test } from "bun:test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import jsonata from "jsonata";
import { parseAllDocuments, parseDocument } from "yaml";

import { CHECKOUT_ROOT } from "../lib/paths.ts";

// Light contract test for the vendor pin manager in renovate.json (ADR 0011,
// amendment 2026-12-11): evaluate its real JSONata query against parsed YAML,
// the way Renovate's `custom.jsonata` manager does, without vendoring Renovate.

interface CustomManager {
  customType: string;
  fileFormat?: string;
  datasourceTemplate?: string;
  packageNameTemplate?: string;
  managerFilePatterns?: string[];
  matchStrings?: string[];
}

interface PackageRule {
  matchManagers?: string[];
  matchFileNames?: string[];
  automerge?: boolean;
  description?: string;
}

interface RenovateConfig {
  customManagers: CustomManager[];
  packageRules: PackageRule[];
}

interface Dependency {
  depName: unknown;
  currentDigest: unknown;
  currentValue: unknown;
}

type Vendor = Record<string, unknown>;

const renovate = JSON.parse(
  readFileSync(join(CHECKOUT_ROOT, "renovate.json"), "utf8"),
) as RenovateConfig;
const managers = renovate.customManagers.filter((manager) => manager.customType === "jsonata");
const manifestSource = readFileSync(join(CHECKOUT_ROOT, "ai-skills.yaml"), "utf8");

const SHA_A = "a".repeat(40);
const SHA_B = "b".repeat(40);

function vendorManager(): CustomManager {
  expect(managers).toHaveLength(1);
  const [manager] = managers;
  if (manager === undefined) throw new Error("renovate.json has no jsonata manager");
  return manager;
}

function vendorQuery(): string {
  const query = vendorManager().matchStrings?.[0];
  if (query === undefined) throw new Error("jsonata manager has no matchStrings[0]");
  return query;
}

/** Parse YAML with Renovate's options: all documents, strict false, unique keys. */
function parseManifest(source: string): unknown[] {
  return parseAllDocuments(source, {
    prettyErrors: true,
    strict: false,
    uniqueKeys: true,
  }).map((document) => {
    expect(document.errors).toEqual([]);
    return document.toJS({ maxAliasCount: 10000 }) as unknown;
  });
}

/** Evaluate the configured query; Renovate accepts one record or a list. */
async function extract(source: string): Promise<Dependency[]> {
  const result: unknown = await jsonata(vendorQuery()).evaluate(parseManifest(source));
  if (result === undefined) return [];
  return (Array.isArray(result) ? result : [result]) as Dependency[];
}

function vendorsOf(source: string): Vendor[] {
  const [document] = parseManifest(source) as { vendors?: Vendor[] }[];
  return document?.vendors ?? [];
}

/** Vendor IDs Renovate would silently skip because `branch` is not a string. */
function vendorsWithoutBranch(vendors: Vendor[]): unknown[] {
  return vendors
    .filter((vendor) => typeof vendor.branch !== "string" || vendor.branch === "")
    .map((vendor) => vendor.id);
}

function expected(vendors: Vendor[]): Dependency[] {
  return vendors.map((vendor) => ({
    depName: vendor.repo,
    currentDigest: vendor.sha,
    currentValue: vendor.branch,
  }));
}

describe("renovate.json vendor pin manager", () => {
  test("targets ai-skills.yaml as YAML with the git-refs datasource", () => {
    const manager = vendorManager();
    expect(manager.fileFormat).toBe("yaml");
    expect(manager.datasourceTemplate).toBe("git-refs");
    // Renovate looks each vendor up as a GitHub repository by its `repo`.
    expect(manager.packageNameTemplate).toBe("https://github.com/{{{depName}}}");
    // Only the root catalog manifest; fixtures and consumer copies stay out.
    expect(manager.managerFilePatterns).toEqual(["/^ai-skills\\.yaml$/"]);
  });

  test("never automerges vendor digest updates", () => {
    const index = renovate.packageRules.findIndex(
      (rule) => rule.matchManagers?.includes("custom.jsonata") && "automerge" in rule,
    );
    expect(index).toBeGreaterThanOrEqual(0);
    const rule = renovate.packageRules[index];
    // The rule must target the manifest the manager reads, or the org
    // preset's digest automerge would still apply to vendor pins.
    expect(rule?.matchFileNames).toEqual(["ai-skills.yaml"]);
    expect(rule?.automerge).toBe(false);
    expect(rule?.description).toBeTruthy();
    // Later rules win in Renovate, so none may turn automerge back on.
    const later = renovate.packageRules.slice(index + 1);
    expect(later.filter((laterRule) => laterRule.automerge === true)).toEqual([]);
  });
});

describe("vendor pin extraction from ai-skills.yaml", () => {
  test("every catalog vendor declares a branch, so Renovate tracks all of them", () => {
    const vendors = vendorsOf(manifestSource);
    expect(vendors.length).toBeGreaterThan(0);
    const missing = vendorsWithoutBranch(vendors);
    expect(
      missing,
      `ai-skills.yaml vendors without a string \`branch\` are silently skipped by ` +
        `Renovate's vendor pin manager; add \`branch: <upstream branch>\` to: ` +
        missing.join(", "),
    ).toEqual([]);
  });

  test("yields exactly one dependency per vendor with repo, sha and branch", async () => {
    const vendors = vendorsOf(manifestSource);
    expect(await extract(manifestSource)).toEqual(expected(vendors));
  });

  test("finds records regardless of field order, indentation and quoting", async () => {
    const source = [
      "apiVersion: ai-skills.dev/v1",
      "publisher: {id: example}",
      "x-decoy:",
      `  vendors: [{repo: decoy/skills, sha: ${SHA_A}, branch: main}]`,
      "vendors:",
      "# indentless sequence, reversed fields, quoted scalars",
      "- branch: 'release'",
      `  sha: "${SHA_A}"`,
      "  repo: first/skills # trailing comment",
      "  id: first",
      "-     id: second",
      `      sha: ${SHA_B}`,
      "      license: MIT",
      "      branch: main",
      "      repo: second/skills",
      "",
    ].join("\n");
    expect(await extract(source)).toEqual([
      { depName: "first/skills", currentDigest: SHA_A, currentValue: "release" },
      { depName: "second/skills", currentDigest: SHA_B, currentValue: "main" },
    ]);
  });

  test("a vendor without branch is skipped by Renovate and flagged by the catalog check", async () => {
    const source = [
      "vendors:",
      "  - id: tracked",
      "    repo: tracked/skills",
      `    sha: ${SHA_A}`,
      "    branch: main",
      "  - id: untracked",
      "    repo: untracked/skills",
      `    sha: ${SHA_B}`,
      "    displayRef: v1.2.3",
      "",
    ].join("\n");
    const vendors = vendorsOf(source);
    // Control: the query itself drops the record, which is why the catalog
    // check above must fail instead of letting the pin go stale silently.
    expect(await extract(source)).toEqual(expected(vendors.slice(0, 1)));
    expect(vendorsWithoutBranch(vendors)).toEqual(["untracked"]);
  });
});

interface ScalarCase {
  name: string;
  field: string;
  value: string;
  version: string;
  ambiguous: boolean;
}

const scalarCases = JSON.parse(
  readFileSync(join(CHECKOUT_ROOT, "tests/fixtures/manifest/scalars.json"), "utf8"),
) as ScalarCase[];

/** Read one `field: value` line the way Renovate's YAML 1.2 parser does. */
function parseScalar(item: ScalarCase, spelling: string): unknown {
  const directive = item.version === "" ? "" : `%YAML ${item.version}\n---\n`;
  const document = parseDocument(`${directive}${item.field}: ${spelling}\n`, {
    prettyErrors: true,
    strict: false,
    uniqueKeys: true,
  });
  return (document.toJS() as Record<string, unknown> | null)?.[item.field];
}

// scalars.py rejects plain spellings that YAML 1.1 (PyYAML) and YAML 1.2 read
// differently. Keep that case list honest against a real YAML 1.2 parser.
describe("vendor sha and branch scalar cases (scalars.json)", () => {
  test.each(scalarCases.map((item) => [item.name, item] as const))(
    "%s: plain spelling diverges only when marked ambiguous",
    (_name, item) => {
      expect(parseScalar(item, item.value) !== item.value).toBe(item.ambiguous);
    },
  );

  test.each(scalarCases.map((item) => [item.name, item] as const))(
    "%s: the quoted spelling always reads as the exact string",
    (_name, item) => {
      expect(parseScalar(item, JSON.stringify(item.value))).toBe(item.value);
    },
  );
});
