import { REPO_SLUG, siteUrl } from "./routes";

/**
 * Managed recipes run through the `sk` launcher and leave a receipt that
 * `sk doctor` reads. Native recipes use the host's own plugin commands and
 * bypass `sk` entirely, so they are verified with the host's tools.
 */
export type InstallPath = "managed" | "native";

/** One host's install path. The Start page and the adoption packet share these. */
export interface InstallRecipe {
  id: string;
  label: string;
  path: InstallPath;
  summary: string;
  commands: string[];
  /** How to confirm the install worked, for this path only. */
  verify: string;
  note?: string;
}

/** Package used in examples; small and present in every release. */
export const EXAMPLE_PACKAGE = "review";

/** Prerequisites for the managed launcher, as in the release README. */
export const LAUNCHER_PREREQUISITES = [
  "Bun, with its global bin directory on PATH.",
  "A supported Node.js version, with optional dependencies enabled so the platform runtime installs.",
  "Network access to the npm registry and github.com.",
];

/**
 * Where to go when the registry does not have the pinned version yet. The
 * release commit sets the version before npm publication finishes, so a
 * fresh pin can briefly be missing from the registry.
 */
export function registryFallback(version: string): string {
  return (
    `If your registry lacks @lgtm-hq/ai-skills@${version} or its platform packages ` +
    "(npm publication can lag the release commit), install from a release asset or " +
    `a git source instead: ${siteUrl("docs/artifacts/#installing-a-pinned-distribution")}`
  );
}

/** The managed install and doctor command for one host argument. */
export function managedCommands(version: string, host: string, pkg: string): string[] {
  return [
    `bun add --global --ignore-scripts @lgtm-hq/ai-skills@${version}`,
    `sk install -y --scope user -a ${host} --bundle ${pkg}`,
    `sk doctor -a ${host}`,
  ];
}

const managedVerify = (pkg: string): string =>
  `In the \`sk doctor\` receipt, look for \`lgtm-hq/${pkg}\` and \`attestation=verified\`. ` +
  "Do not rely on `sk list`: it lists packages even when installed=none.";

/**
 * Install recipes for a release. Commands follow the release README; the
 * version comes from pyproject.toml.
 */
export function installRecipes(version: string, pkg = EXAMPLE_PACKAGE): InstallRecipe[] {
  return [
    {
      id: "sk",
      label: "sk launcher",
      path: "managed",
      summary:
        "Managed delivery copies skills into user directories. It requires --scope user or --global. Replace -a cursor with -a claude-code, -a codex or -a copilot for other hosts.",
      commands: managedCommands(version, "cursor", pkg),
      verify: managedVerify(pkg),
      note: "Upgrade the pinned launcher before running sk update --global to move to a new release; sk rollback --global restores the previous generation.",
    },
    {
      id: "claude-code",
      label: "Claude Code",
      path: "native",
      summary:
        "The host marketplace bypasses sk. Add the marketplace at the release tag, then install a plugin by its id.",
      commands: [
        `claude plugin marketplace add ${REPO_SLUG}@v${version}`,
        `claude plugin install git-pr@ai-skills`,
      ],
      verify: "Run `claude plugin list` and confirm git-pr@ai-skills is listed.",
      note: "Pinned to the tag. Without @v<version>, marketplace add tracks the default branch.",
    },
    {
      id: "cursor",
      label: "Cursor",
      path: "native",
      summary:
        "This local plugin link bypasses sk. The clone is pinned to the release tag. For a managed install, use the sk launcher tab with -a cursor; Cursor administrators can also import the repository in Dashboard under Plugins.",
      commands: [
        `git clone --depth 1 --branch v${version} https://github.com/${REPO_SLUG}.git`,
        "mkdir -p ~/.cursor/plugins/local",
        'ln -s "$(pwd)/ai-skills" ~/.cursor/plugins/local/ai-skills',
      ],
      verify:
        "Confirm ~/.cursor/plugins/local/ai-skills points at the clone and that a skill fires in Cursor.",
    },
    {
      id: "copilot",
      label: "GitHub Copilot",
      path: "native",
      summary:
        "The host marketplace bypasses sk. Copilot's repository shorthand follows the default branch and has no pin; skip it if you need a fixed revision and use the sk launcher with -a copilot instead.",
      commands: [
        `copilot plugin marketplace add ${REPO_SLUG}`,
        `copilot plugin install git-pr@ai-skills`,
      ],
      verify: "Run `copilot plugin list` and confirm git-pr@ai-skills is listed.",
      note: "Not pinned: tracks main.",
    },
    {
      id: "codex",
      label: "Codex",
      path: "managed",
      summary: "Use the managed launcher; the root Codex marketplace lists no packages.",
      commands: managedCommands(version, "codex", pkg),
      verify: managedVerify(pkg),
    },
  ];
}
