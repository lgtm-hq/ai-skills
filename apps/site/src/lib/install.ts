import { REPO_SLUG } from "./routes";

/** One host's install path. The Start page and the adoption packet share these. */
export interface InstallRecipe {
  id: string;
  label: string;
  summary: string;
  commands: string[];
  note?: string;
}

/**
 * Install recipes for a release. Commands follow the repository README; the
 * version comes from pyproject.toml and the example package from bundles.yaml.
 */
export function installRecipes(version: string, examplePackage: string): InstallRecipe[] {
  const launcher = `bun add --global --ignore-scripts @lgtm-hq/ai-skills@${version}`;
  return [
    {
      id: "sk",
      label: "sk launcher",
      summary:
        "Install the pinned launcher, then choose packages and agents interactively or pass them explicitly. It writes user skills for Cursor, Claude Code, Codex and Copilot.",
      commands: [launcher, "sk list", "sk install --global", "sk update --global"],
      note: "Upgrade the pinned launcher before running `sk update --global` to move to a new release.",
    },
    {
      id: "claude-code",
      label: "Claude Code",
      summary: "Add the marketplace at a release tag, then install a plugin by its id.",
      commands: [
        `claude plugin marketplace add ${REPO_SLUG}@v${version}`,
        `claude plugin install ${examplePackage}@ai-skills`,
      ],
      note: "Without a tag, `marketplace add` tracks the default branch.",
    },
    {
      id: "cursor",
      label: "Cursor",
      summary:
        "Clone the repository and link the catalog into Cursor's local plugin directory. Teams and Enterprise can import the repository from Dashboard → Plugins instead.",
      commands: [
        `git clone https://github.com/${REPO_SLUG}.git`,
        "mkdir -p ~/.cursor/plugins/local",
        'ln -s "$(pwd)/ai-skills" ~/.cursor/plugins/local/ai-skills',
      ],
    },
    {
      id: "copilot",
      label: "GitHub Copilot",
      summary: "Add the marketplace, then install a plugin by its id.",
      commands: [
        `copilot plugin marketplace add ${REPO_SLUG}`,
        `copilot plugin install ${examplePackage}@ai-skills`,
      ],
      note: "Copilot's `marketplace add` takes OWNER/REPO and tracks the default branch.",
    },
    {
      id: "codex",
      label: "Codex",
      summary: "Install the pinned launcher and write user skills for Codex.",
      commands: [launcher, `sk install -y --scope user -a codex --bundle ${examplePackage}`],
    },
  ];
}

/** Verify command for an installed launcher and its expected output. */
export function verifyCommand(version: string): { command: string; expected: string } {
  return { command: "sk --version", expected: version };
}
