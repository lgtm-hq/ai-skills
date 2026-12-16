/**
 * Plain-text agent artifacts: the /llms.txt router and the /llms/adopt.txt
 * task packet. Both are generated from the same repository data as the HTML
 * pages, so they cannot drift from the catalog.
 */
import { installRecipes, verifyCommand } from "./install";
import { provenanceLines } from "./provenance";
import { markdownRoute, siteUrl } from "./routes";
import { namedPackages, ungroupedSkills, type SiteData } from "./site-data";

/** Exact wording of the count rule; the artifact gate checks it against the sources. */
export function countSentence(data: SiteData): string {
  const ungrouped = ungroupedSkills(data).length;
  return (
    `The catalog has ${namedPackages(data).length} packages (bundles) and ` +
    `${data.skills.length} first-party skills; ${ungrouped} of those skills ship ` +
    "outside the named packages."
  );
}

function examplePackage(data: SiteData): string {
  const first = namedPackages(data)[0];
  if (!first) throw new Error("bundles.yaml has no named package");
  return first.id;
}

function alwaysTrue(data: SiteData): string[] {
  const { version } = data.provenance;
  return [
    countSentence(data),
    `The npm launcher version matches the git tag: \`@lgtm-hq/ai-skills@${version}\` is \`v${version}\`.`,
    "`--skill <id>` is an alias for `--bundle <id>`.",
    "Native `marketplace add` tracks the default branch unless you append a git tag.",
    `Each of the ${data.vendors.length} vendor catalogs is pinned to a full commit SHA in vendors.yaml.`,
    "A delivery mode that does not fit the scope is rejected; the scope never changes silently.",
    "bundles.yaml and vendors.yaml are generated from ai-skills.yaml.",
    "Cursor CLI results do not certify Cursor IDE behavior.",
  ];
}

function doNot(data: SiteData): string[] {
  const { version } = data.provenance;
  return [
    "Do not install first-party skills from `main` by package version: on `main` the npm version is `0.0.0-dev`, which is not a release tag.",
    `Do not give commands or flags from \`main\` for release ${version} when channel is main-unreleased; read that release's README instead.`,
    "Do not install the launcher without `--ignore-scripts`; it needs no install lifecycle scripts.",
    "Do not hand-edit bundles.yaml or vendors.yaml; edit ai-skills.yaml and regenerate.",
    "Do not edit files a managed install wrote; missing or edited files stop the whole operation.",
    "Do not invent package or skill ids; take them from catalog.json.",
  ];
}

const bullets = (lines: string[]): string => lines.map((line) => `- ${line}`).join("\n");

/** The /llms.txt router (llmstxt.org format). */
export function llmsTxt(data: SiteData): string {
  const verify = verifyCommand(data.provenance.version);
  const named = namedPackages(data).length;
  return `# ai-skills

> Canonical Agent Skills library from lgtm-hq. First-party skills ship as plugins for Claude Code, Cursor, GitHub Copilot and Codex; third-party vendor catalogs ship pinned to commit SHAs.

${provenanceLines(data.provenance).join("\n")}

Not for: hosts other than Claude Code, Cursor, GitHub Copilot and Codex, or skills you plan to edit in place (fork the repository instead).

## Tasks

- [Adopt ai-skills](${siteUrl("llms/adopt.txt")}): preconditions, host decision tree, exact install commands and verification in one fetch.
- [Machine catalog](${siteUrl("catalog.json")}): ${named} packages, ${data.skills.length} skills, trigger phrases and vendor pins as JSON ([schema](${siteUrl("catalog.schema.json")})).
- [Docs index](${siteUrl(markdownRoute("docs/"))}): every published document as raw Markdown.
- [Artifacts and verification](${siteUrl(markdownRoute("docs/artifacts/"))}): deterministic capability artifacts, pinned distributions, offline attestation and organization policy.
- [Glossary](${siteUrl(markdownRoute("docs/glossary/"))}): one canonical term per concept.

## Always true

${bullets(alwaysTrue(data))}

## Do not

${bullets(doNot(data))}

## Verify

Command: \`${verify.command}\`
Expected output: \`${verify.expected}\`
`;
}

/** The /llms/adopt.txt single-fetch adoption packet. */
export function adoptTxt(data: SiteData): string {
  const { version } = data.provenance;
  const verify = verifyCommand(version);
  const recipes = installRecipes(version, examplePackage(data));
  const commands = recipes
    .map(
      (recipe) =>
        `### ${recipe.label}\n\n${recipe.summary}\n\n\`\`\`sh\n${recipe.commands.join("\n")}\n\`\`\`${
          recipe.note ? `\n\n${recipe.note}` : ""
        }`,
    )
    .join("\n\n");
  const packages = data.packages
    .map((entry) => {
      const skills = data.skills
        .filter((skill) => skill.packageId === entry.id)
        .map((skill) => `- \`${skill.id}\`: ${skill.description}`)
        .join("\n");
      const heading = entry.data.grouped
        ? `### \`${entry.id}\`: ${entry.data.name}`
        : "### Other (not in a named package)";
      return `${heading}\n\n${entry.data.description}\n\n${skills}`;
    })
    .join("\n\n");
  const vendors = data.vendors
    .map(
      ({ id, data: vendor }) =>
        `- \`${id}\`: ${vendor.repo} at \`${vendor.sha}\` (${vendor.license}); plugins: ${vendor.plugins
          .map((plugin) => `\`${plugin.id}\``)
          .join(", ")}`,
    )
    .join("\n");
  return `# Adopt ai-skills

${provenanceLines(data.provenance).join("\n")}

Single-fetch adoption packet for ai-skills ${version}. It covers preconditions, choosing a host and packages, exact commands and verification. ${countSentence(data)}

## Preconditions

- Bun on PATH for the \`sk\` launcher (npm also works; see the artifacts guide).
- Network access to the npm registry and github.com.
- git, for the Cursor local install.
- One supported host: Claude Code, Cursor, GitHub Copilot or Codex.

## Decision tree

1. Several hosts, or you want managed updates and rollback: use the sk launcher.
2. Claude Code only: use the Claude Code marketplace commands.
3. GitHub Copilot only: use the Copilot marketplace commands.
4. Cursor: link a local clone, or import the repository from Dashboard → Plugins on Teams and Enterprise.
5. Codex: use the sk launcher with \`-a codex\`.
6. Choose packages from the list below by the work the user does. If unsure, start with \`${examplePackage(data)}\`.
7. Use user scope unless the user asks for files in the repository.

## Commands

${commands}

## Packages

${packages}

## Vendor catalogs

Installed through the launcher, each pinned to a full commit SHA:

${vendors}

## Verify

Run \`${verify.command}\`. Expected output: \`${verify.expected}\`.
Then run \`sk list\` and confirm the packages you installed are listed.

## Do not

${bullets(doNot(data))}

## Read next

- Artifacts, pinned distributions and offline attestation: ${siteUrl(markdownRoute("docs/artifacts/"))}
- Provenance and lineage: ${siteUrl(markdownRoute("docs/provenance/"))}
- Glossary: ${siteUrl(markdownRoute("docs/glossary/"))}
- Machine catalog: ${siteUrl("catalog.json")}
`;
}
