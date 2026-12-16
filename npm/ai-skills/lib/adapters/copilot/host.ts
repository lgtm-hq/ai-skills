import type { HostDefinition } from "../types.ts";

/**
 * No #563 probe covered Copilot (docs/parity/README.md: "no Copilot claim was
 * tested"). The scope table follows the CLI 1.0.89 surface recorded in #584:
 * `plugin marketplace add` takes `owner/repo`, a URL or a local path and no
 * ref; `plugin install` takes no scope flag.
 */
const CLI_SURFACE = "https://github.com/lgtm-hq/ai-skills/issues/584";

/** GitHub Copilot: native plugins through the `copilot` CLI, skills under `.copilot/skills`. */
export const COPILOT_HOST: HostDefinition = {
  id: "copilot",
  label: "GitHub Copilot (plugin CLI)",
  skillDir: ".copilot/skills",
  defaultMode: "native-plugin",
  native: {
    kind: "cli",
    adapter: "copilot-cli",
    binary: "copilot",
    scopeFlag: false,
    scopes: {
      project: {
        alternative: "repo-materialize",
        evidence: [CLI_SURFACE],
        reason:
          "copilot-cli has no project-scoped plugins (`copilot plugin install` takes no scope)",
        state: "adapter-missing",
        supported: false,
      },
      user: { supported: true, evidence: [CLI_SURFACE] },
    },
  },
};
