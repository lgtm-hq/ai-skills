import type { HostRoles, RoleCell, RoleFormat } from "../../roles/cells.ts";
import { CURSOR_HOST } from "./host.ts";

const EVIDENCE = "docs/parity/evidence/cursor/ide/none";
const MEASURED = "Cursor IDE 3.27.22 (darwin-arm64, no policy) invoked it and removal was verified";

/** A measured, supported Cursor cell writing `format` files into `dir`. */
function supported(record: string, dir: string, format: RoleFormat): RoleCell {
  return {
    evidence: [`${EVIDENCE}/${record}.yaml`],
    reason: MEASURED,
    state: "supported",
    target: { dir, format, kind: "directory" },
  };
}

const PROJECT_PLUGIN: RoleCell = {
  evidence: [],
  reason:
    "Cursor 3.27.22 did not load <repo>/.cursor/plugins/local after two restarts " +
    "(docs/parity, #584)",
  state: "adapter-missing",
};

/**
 * Cursor role cells (#563 personal IDE evidence, no policy). Rules, agents
 * and commands were each invoked from the user plugin root, `~/.cursor` and
 * the project `.cursor`. Policy restrictions are a separate layer (#582).
 * Tool restrictions and model selection in agent files were not measured,
 * so the agent format does not carry them.
 */
export const CURSOR_ROLES: HostRoles = {
  cells: {
    instruction: {
      "native-plugin/project": PROJECT_PLUGIN,
      "native-plugin/user": supported("instruction-user-native-plugin", "rules", "cursor-rule"),
      "repo-materialize/project": supported(
        "instruction-project-repo-materialize",
        ".cursor/rules",
        "cursor-rule",
      ),
      "user-explode/user": supported(
        "instruction-user-user-explode",
        ".cursor/rules",
        "cursor-rule",
      ),
    },
    specialist: {
      "native-plugin/project": PROJECT_PLUGIN,
      "native-plugin/user": supported("specialist-user-native-plugin", "agents", "cursor-agent"),
      "repo-materialize/project": supported(
        "specialist-project-repo-materialize",
        ".cursor/agents",
        "cursor-agent",
      ),
      "user-explode/user": supported(
        "specialist-user-user-explode",
        ".cursor/agents",
        "cursor-agent",
      ),
    },
    workflow: {
      "native-plugin/project": PROJECT_PLUGIN,
      "native-plugin/user": supported("workflow-user-native-plugin", "commands", "cursor-command"),
      "repo-materialize/project": supported(
        "workflow-project-repo-materialize",
        ".cursor/commands",
        "cursor-command",
      ),
      "user-explode/user": supported(
        "workflow-user-user-explode",
        ".cursor/commands",
        "cursor-command",
      ),
    },
  },
  fallback: { reason: "no Cursor evidence records this pair", state: "unverified" },
  host: CURSOR_HOST.id,
  // Suspected loss: a user-only skill answered without being named (ue-skill-autoinvoke).
  skillInvocation: "unverified",
};
