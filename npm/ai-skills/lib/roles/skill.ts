/**
 * Invocation gate for skills delivered as skills.
 *
 * A skill that sets `disable-model-invocation: true` is user-only. On a host
 * that is not recorded as enforcing that field, the delivered skill is
 * model-invocable: a widening loss strict projection rejects unless an
 * `overrides.projection` entry accepts it for that capability.
 */
import { join } from "node:path";

import type {
  KeptSkill,
  Mode,
  ProjectionAcceptance,
  ProjectionRecord,
  ReadOnlyFs,
  Scope,
} from "../adapters/types.ts";
import { assertSkillSource } from "../adapters/fs.ts";
import type { HostRoles } from "./cells.ts";
import type { Invocation } from "./semantics.ts";
import { diffSemantics, gateProjection, normalizeNewlines, splitFrontmatter } from "./semantics.ts";

/** Frontmatter line that restricts a skill to explicit user invocation. */
const DISABLE_LINE = /^disable-model-invocation:\s*true\s*(?:#.*)?$/m;

/**
 * Who may invoke a skill, from its `SKILL.md` text.
 *
 * Frontmatter that is not strict YAML (common in vendor skills) is scanned
 * line by line, so an unparsable header never hides the restriction.
 */
export function skillInvocation(text: string): Invocation {
  try {
    const { data } = splitFrontmatter(text, "SKILL.md");
    return data["disable-model-invocation"] === true ? "user-only" : "model";
  } catch {
    // CR and CRLF line endings are normalized as the engine does first.
    const header = /^---\n([\s\S]*?)\n---/.exec(normalizeNewlines(text));
    return header && DISABLE_LINE.test(header[1]!) ? "user-only" : "model";
  }
}

/** Destination and consumer answers for `gateSkills`. */
export interface SkillGateTarget {
  roles: HostRoles;
  mode: Mode;
  scope: Scope;
  owner: string;
  publisher?: string;
  acceptances: readonly ProjectionAcceptance[];
  /** Scope the route really delivers to, when it differs from `scope`. */
  effectiveScope?: Scope;
}

/**
 * Judge every kept skill's invocation restriction on one host.
 *
 * @returns Records for the skills that lost a field (accepted losses).
 * @throws {ProjectionRejectedError} For a user-only skill on a host that does
 *   not enforce the restriction, unless accepted.
 */
export async function gateSkills(
  fs: ReadOnlyFs,
  skills: readonly KeptSkill[],
  target: SkillGateTarget,
): Promise<ProjectionRecord[]> {
  const records: ProjectionRecord[] = [];
  for (const skill of skills) {
    // A missing or unreadable entrypoint cannot be judged, so it is never
    // delivered as unrestricted: the plan fails closed.
    await assertSkillSource(fs, skill.name, skill.source);
    const entry = join(skill.source, "SKILL.md");
    let text: string;
    try {
      const info = await fs.stat(entry);
      if (!info.isFile()) {
        throw new Error("not a regular file");
      }
      text = new TextDecoder("utf-8", { fatal: true }).decode(await fs.readFile(entry));
    } catch (error) {
      throw new Error(
        `${skill.name}: cannot read its entrypoint ${entry} to judge its invocation ` +
          `restriction (${error instanceof Error ? error.message : String(error)})`,
        { cause: error },
      );
    }
    const invocation = skillInvocation(text);
    const delivered: Invocation =
      target.roles.skillInvocation === "preserve" ? invocation : "model";
    const lost = diffSemantics(
      { activation: null, invocation, permissions: null },
      { activation: null, invocation: delivered, permissions: null },
    );
    if (lost.length === 0) {
      continue;
    }
    records.push(
      gateProjection(
        {
          host: target.roles.host,
          id: skill.name,
          mode: target.mode,
          owner: target.owner,
          role: "skill",
          scope: target.scope,
          ...(target.effectiveScope === undefined ? {} : { effectiveScope: target.effectiveScope }),
          ...(target.publisher === undefined ? {} : { publisher: target.publisher }),
        },
        lost,
        target.acceptances,
      ),
    );
  }
  return records;
}
