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
import type { HostRoles } from "./cells.ts";
import type { Invocation } from "./semantics.ts";
import { diffSemantics, gateProjection, splitFrontmatter } from "./semantics.ts";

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
    const header = /^---\r?\n([\s\S]*?)\r?\n---/.exec(text);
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
    let text: string;
    try {
      text = new TextDecoder().decode(await fs.readFile(join(skill.source, "SKILL.md")));
    } catch {
      // Source checks elsewhere reject a missing SKILL.md; nothing to judge here.
      continue;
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
          ...(target.publisher === undefined ? {} : { publisher: target.publisher }),
        },
        lost,
        target.acceptances,
      ),
    );
  }
  return records;
}
