import { ROLES } from "../types.ts";
import type { HostDefinition, Mode, Scope } from "../types.ts";

/** Cursor IDE 3.27.22 on macOS 27.2 (darwin-arm64), no policy (#563). */
const IDE_EVIDENCE = "docs/parity/evidence/cursor/ide/none";

function cells(scope: Scope, mode: Mode): string[] {
  return ROLES.map((role) => `${IDE_EVIDENCE}/${role}-${scope}-${mode}.yaml`);
}

/** Cursor: native plugins as a local tree drop, skills under `.cursor/skills`. */
export const CURSOR_HOST: HostDefinition = {
  id: "cursor",
  label: "Cursor (~/.cursor/plugins/local)",
  skillDir: ".cursor/skills",
  defaultMode: "native-plugin",
  native: {
    kind: "tree",
    adapter: "cursor-drop",
    pluginsDir: ".cursor/plugins/local",
    versionBinary: "cursor",
    scopes: {
      // Six `adapter-missing/absent` cells: <repo>/.cursor/plugins/local
      // loaded no plugin or role after two restarts. Later support needs new
      // host evidence, never a directory check.
      project: {
        alternative: "repo-materialize",
        alternativeEvidence: cells("project", "repo-materialize"),
        evidence: cells("project", "native-plugin"),
        reason:
          "Cursor IDE 3.27.22 loaded no plugin or role from <repo>/.cursor/plugins/local " +
          "after two restarts",
        state: "adapter-missing",
        supported: false,
      },
      user: { supported: true, evidence: cells("user", "native-plugin") },
    },
  },
};
