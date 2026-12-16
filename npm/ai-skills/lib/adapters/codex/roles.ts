import { isAbsolute, join, resolve } from "node:path";

import type { HostRoles, RoleCell } from "../../roles/cells.ts";
import { CODEX_HOST } from "./host.ts";

const EVIDENCE = "docs/parity/evidence/codex";

const NO_NATIVE: Pick<RoleCell, "state" | "reason"> = {
  reason: "the gateway registers no Codex native plugin route yet (#384)",
  state: "adapter-missing",
};

/** A Codex file-mode cell that was never invoked in the recorded probe. */
function unverified(record: string, reason: string): RoleCell {
  return { evidence: [`${EVIDENCE}/${record}.yaml`], reason, state: "unverified" };
}

const NO_SPECIALIST =
  "Codex 0.164.0 specialist invocation was not tested; an accepted envelope key is not " +
  "proof it is interpreted";
const NO_WORKFLOW =
  "Codex 0.164.0 standalone prompt/command routes were not tested; native commands " +
  "became model-visible skills (partial, R047/R057), not user-only workflows";

/**
 * Codex role cells (#563 CLI evidence, 0.164.0 linux-x86_64). Only the
 * user and repository `AGENTS.md` instructions invoked; both are shared
 * files, so they receive an opt-in marker block.
 */
export const CODEX_ROLES: HostRoles = {
  cells: {
    instruction: {
      "native-plugin/project": { ...NO_NATIVE, evidence: [] },
      "native-plugin/user": { ...NO_NATIVE, evidence: [] },
      "repo-materialize/project": {
        evidence: [`${EVIDENCE}/instruction-project-repo-materialize.yaml`],
        reason: "Codex 0.164.0 invoked the repository-root AGENTS.md instruction (R039)",
        state: "supported",
        target: { file: "AGENTS.md", format: "agents-md", kind: "marker-block" },
      },
      "user-explode/user": {
        evidence: [`${EVIDENCE}/instruction-user-user-explode.yaml`],
        reason: "Codex 0.164.0 invoked the $CODEX_HOME/AGENTS.md instruction (R034)",
        state: "supported",
        target: { file: ".codex/AGENTS.md", format: "agents-md", kind: "marker-block" },
      },
    },
    specialist: {
      "native-plugin/project": { ...NO_NATIVE, evidence: [] },
      "native-plugin/user": { ...NO_NATIVE, evidence: [] },
      "repo-materialize/project": unverified("specialist-project-repo-materialize", NO_SPECIALIST),
      "user-explode/user": unverified("specialist-user-user-explode", NO_SPECIALIST),
    },
    workflow: {
      "native-plugin/project": { ...NO_NATIVE, evidence: [] },
      "native-plugin/user": { ...NO_NATIVE, evidence: [] },
      "repo-materialize/project": unverified("workflow-project-repo-materialize", NO_WORKFLOW),
      "user-explode/user": unverified("workflow-user-user-explode", NO_WORKFLOW),
    },
  },
  /**
   * Codex reads its user AGENTS.md from `$CODEX_HOME` (R034). The gateway
   * writes the measured default, `~/.codex/AGENTS.md`, so a configured home
   * anywhere else is refused rather than written somewhere Codex never reads.
   */
  assertEnvironment(cell, env) {
    if (cell.mode !== "user-explode") {
      return;
    }
    const configured = (env.vars ?? process.env).CODEX_HOME;
    if (configured === undefined || configured === "") {
      return;
    }
    const measured = join(env.home, ".codex");
    if (!isAbsolute(configured) || resolve(configured) !== resolve(measured)) {
      throw new Error(
        `CODEX_HOME is set to ${configured}, so Codex reads its user AGENTS.md there, ` +
          `not from the measured ${join(measured, "AGENTS.md")} the gateway writes. Nothing ` +
          "was written. Unset CODEX_HOME (or point it at ~/.codex), or install the " +
          "instruction at project scope (repo-materialize, AGENTS.md).",
      );
    }
  },
  fallback: { reason: "no Codex evidence records this pair", state: "unverified" },
  host: CODEX_HOST.id,
  // R031: a native skill was selected despite disable-model-invocation: true.
  skillInvocation: "unverified",
};
