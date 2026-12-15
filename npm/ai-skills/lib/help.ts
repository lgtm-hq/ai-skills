import { hostIds } from "./adapters/hosts.ts";
import { getPackageVersion } from "./package-version.ts";

export const COMMANDS = {
  install: "Install whole skill bundles (default).",
  list: "List managed bundles and their status.",
  vendors: "List vendor repositories and pins.",
  update: "Update managed bundles.",
  remove: "Remove managed bundles.",
  adopt: "Import existing skill installations.",
  doctor: "Check host capabilities and managed installations.",
  rollback: "Restore the previous generation for a scope.",
};

export type Command = keyof typeof COMMANDS;

/** Use this package's version even inside another project's package script. */
export function gatewayVersion(): string {
  return getPackageVersion({ env: {} });
}

export function singleSkillNote(name = "<name>"): string {
  return (
    `For a single skill, use npx skills add lgtm-hq/ai-skills --skill ${name}\n` +
    "(unmanaged, updated separately from sk update)."
  );
}

const SELECTORS = `  --bundle <id>       Select a whole skill bundle. Repeat --bundle for multiple bundles.
  --skill <id>        Alias for --bundle.`;
const SCOPE = `  --scope <scope>     Use the user scope (default) or the current project (user, project).
  -g, --global        Deprecated: --scope user.
  --project           Deprecated: --scope project.
  -y, --yes           Run unattended with an explicit scope.`;
const AGENT = `  -a, --agent <name>  Repeat for multiple agents (${hostIds().join(", ")}).`;
const KEEP = "  --keep-generations <n>  Retain this many generations for rollback.";
const ARTIFACTS = "  Bundled engine options: --artifacts <dir>, --digest <pin>, --frozen, --json.";

const OPTIONS: Record<Command, string[]> = {
  install: [
    SELECTORS,
    "  --vendor <id>       Install every bundle from a vendor.",
    AGENT,
    SCOPE,
    "  --dry-run           Preview the install without applying it.",
    "  --copy              Copy files instead of symlinking.",
    "  --on-conflict <policy>  Use overwrite for unattended installs.",
    "  --mode <mode>       Delivery mode: native-plugin, user-explode or repo-materialize.",
    "  --allow-marker-block  Let a shared file such as AGENTS.md get a managed block.",
    "  --projector <mode>  Deprecated: native or explode (use --mode).",
    "  --unmanaged         Hand off to the upstream skills CLI without a gateway lock.",
    KEEP,
    ARTIFACTS,
    "  Engine filters: --exclude <selector>, --deny-origin <origin>.",
  ],
  list: [SCOPE],
  vendors: [],
  update: [
    SELECTORS,
    AGENT,
    SCOPE,
    KEEP,
    ARTIFACTS,
    "  --dry-run           Preview the engine update.",
  ],
  remove: [SELECTORS, AGENT, SCOPE, KEEP],
  adopt: [AGENT, SCOPE],
  doctor: [
    AGENT,
    SCOPE,
    "  --repair            Restore missing files.",
    "  --migrate <agent>   Change delivery for an installed agent.",
  ],
  rollback: [SCOPE, KEEP, "  --dry-run           Preview the rollback."],
};

/** Print only options supported by the selected command. */
export function formatHelp(command?: Command): string {
  if (command) {
    return [
      `Usage: sk ${command} [options]`,
      COMMANDS[command],
      "",
      ...OPTIONS[command],
      "  -h, --help          Show this help.",
      ...(command === "install"
        ? [
            "",
            "For managed installs with -y, specify a bundle or vendor, scope and agent.",
            "Run from an ai-skills checkout for managed first-party bundles.",
            singleSkillNote(),
          ]
        : []),
    ].join("\n");
  }
  return [
    "Usage: sk [command] [options]",
    "Run sk without arguments to choose whole skill bundles interactively.",
    "",
    ...Object.entries(COMMANDS).map(([name, description]) => `  ${name.padEnd(12)}${description}`),
    "",
    SELECTORS,
    "  -h, --help          Show help. Use sk <command> --help for details.",
    "  -V, --version       Print the installed gateway version.",
    "",
    "Example: sk install --bundle git-pr",
    singleSkillNote(),
  ].join("\n");
}
