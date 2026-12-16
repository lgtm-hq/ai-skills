import type { HostDefinition } from "../types.ts";

const EVIDENCE = "docs/parity/evidence/claude-code";
const FINDINGS = "docs/parity/README.md#findings-for-584";

/** Claude Code: native plugins through the `claude` CLI, skills under `.claude/skills`. */
export const CLAUDE_CODE_HOST: HostDefinition = {
  id: "claude-code",
  label: "Claude Code (plugin CLI)",
  skillDir: ".claude/skills",
  defaultMode: "native-plugin",
  native: {
    kind: "cli",
    adapter: "claude-cli",
    binary: "claude",
    // Claude Code 2.1.310 takes `-s, --scope <user|project|local>` on plugin
    // install, uninstall and marketplace add (R019–R028, R054, R080–R093).
    scopeFlag: true,
    // Earlier gateways registered the user envelope under this name.
    userMarketplace: "ai-skills",
    scopes: {
      project: {
        supported: true,
        evidence: [`${EVIDENCE}/skill-project-native-plugin.yaml`, FINDINGS],
      },
      user: {
        supported: true,
        evidence: [`${EVIDENCE}/skill-user-native-plugin.yaml`, FINDINGS],
      },
    },
  },
};
