import type { HostDefinition } from "../types.ts";

/**
 * Only the managed engine can qualify native delivery for the selected skills.
 */
export const CODEX_HOST: HostDefinition = {
  id: "codex",
  label: "Codex (~/.codex/skills)",
  skillDir: ".codex/skills",
  defaultMode: "user-explode",
  engineProbe: {
    binary: "codex",
    args: ["plugin", "marketplace", "list", "--json"],
    list: "marketplaces",
  },
  native: null,
};
