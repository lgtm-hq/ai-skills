import type { HostRoles } from "../../roles/cells.ts";
import { CLAUDE_CODE_HOST } from "./host.ts";

/**
 * Claude Code role cells (#563 CLI evidence, 2.1.310 linux-x86_64).
 *
 * Every instruction, specialist and workflow cell is `unverified`: the
 * isolated probe config was unauthenticated, so no model-role invocation
 * was ever observed. File placement is not semantic evidence, so no target
 * (`CLAUDE.md` import, `.claude/agents`, `.claude/commands`) is registered
 * until a probe invokes it.
 */
export const CLAUDE_CODE_ROLES: HostRoles = {
  cells: {},
  fallback: {
    reason:
      "Claude Code 2.1.310 probes could not authenticate, so invocation was never " +
      "observed (docs/parity/evidence/claude-code)",
    state: "unverified",
  },
  host: CLAUDE_CODE_HOST.id,
  // Claude Code defines disable-model-invocation (host_attributes.yaml: preserve).
  skillInvocation: "preserve",
};
