import { lstat, readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { parseDocument } from "yaml";

import manifestSchema from "../../data/schema/ai-skills.v1.schema.json" with { type: "json" };
import { isCode } from "../journal/durable.ts";
import { REPO_POLICY_FILE } from "../modes/repo.ts";
import { defaultProfilePath, readProfilePolicy } from "../profile.ts";
import { mergePolicy } from "./merge.ts";
import type { Policy, PolicySource } from "./merge.ts";
import { decodePolicyText, parsePolicy } from "./schema.ts";

export interface PolicyInputs {
  env?: Record<string, string | undefined>;
  systemPath?: string;
  profilePath?: string;
  cwd?: string;
  home?: string;
}

async function present(path: string): Promise<boolean> {
  try {
    await lstat(path);
    return true;
  } catch (error) {
    if (isCode(error, "ENOENT")) return false;
    throw error;
  }
}

/** From a subdirectory, use the containing work tree's policy even for user scope. */
async function repository(cwd: string): Promise<string> {
  for (let dir = resolve(cwd); ; dir = dirname(dir)) {
    if (await present(join(dir, ".git"))) return dir;
    if (dir === dirname(dir)) return cwd;
  }
}

async function read(path: string): Promise<Record<string, unknown>> {
  const data = await readFile(path);
  const doc = parseDocument(decodePolicyText(data, path), {
    uniqueKeys: true,
  });
  const problem = doc.errors[0] ?? doc.warnings[0];
  if (problem) throw new Error(`${path}: ${problem.message}`);
  const result: unknown = doc.toJS();
  if (!result || typeof result !== "object" || Array.isArray(result)) {
    throw new Error(`${path}: expected a mapping`);
  }
  return result as Record<string, unknown>;
}

/** Only an absent default is optional. A named file or broken link must be readable. */
export async function loadPolicy(inputs: PolicyInputs = {}): Promise<Policy> {
  const env = inputs.env ?? process.env;
  const system =
    inputs.systemPath ??
    (process.platform === "win32"
      ? join(env.ProgramData ?? "C:\\ProgramData", "ai-skills", "policy.yaml")
      : "/etc/ai-skills/policy.yaml");
  const sources: PolicySource[] = [];
  if (await present(system))
    sources.push({ path: system, document: parsePolicy(await read(system), system) });
  const explicit = env.AI_SKILLS_POLICY;
  if (explicit !== undefined) {
    const path = resolve(inputs.cwd ?? process.cwd(), explicit);
    sources.push({ path, document: parsePolicy(await read(path), path) });
  }
  const repo = join(await repository(inputs.cwd ?? process.cwd()), REPO_POLICY_FILE);
  let configRules: unknown[] = [];
  if (await present(repo)) {
    const manifest = await read(repo);
    if (
      "apiVersion" in manifest &&
      manifest.apiVersion !== manifestSchema.properties.apiVersion.const
    ) {
      throw new Error(`${repo}: unknown manifest apiVersion`);
    }
    const config = (manifest.overrides as { config?: unknown } | undefined)?.config;
    if (config !== undefined) {
      if (!Array.isArray(config)) throw new Error("invalid overrides.config");
      configRules = config;
    }
    if ("policy" in manifest)
      sources.push({ path: repo, document: parsePolicy(manifest.policy, repo, true) });
  }
  const profile = inputs.profilePath ?? defaultProfilePath(env, inputs.home ?? homedir());
  if (await present(profile)) {
    const document = await readProfilePolicy(profile);
    if (document) sources.push({ path: profile, document });
  }
  return { ...mergePolicy(sources), ...(configRules.length ? { configRules } : {}) };
}
