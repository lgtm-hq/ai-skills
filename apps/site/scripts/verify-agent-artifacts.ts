/**
 * Post-build gate for the agent-facing artifacts in dist/.
 *
 * Checks (every problem is reported, then the script exits 1):
 * - token budgets for llms.txt and the task packets (estimate: characters / 4);
 * - the provenance stamp on llms.txt, the packets and catalog.json;
 * - catalog.json against its schema, and its counts against bundles.yaml,
 *   vendors.yaml and skills/*\/SKILL.md, plus the count sentence in llms.txt
 *   and the count on the skills page;
 * - 1:1 parity between Markdown-sourced HTML routes and their .md mirrors;
 * - every same-site link and fragment resolves in the built output;
 * - no unrendered Astro syntax in the HTML.
 *
 * Usage: bun scripts/verify-agent-artifacts.ts [dist-dir]
 * The repository ADRs forbid authored JavaScript, so this gate is TypeScript run by Bun.
 */
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { parse } from "yaml";
import { catalogSchema } from "../src/lib/catalog-json";
import { CHANNELS } from "../src/lib/provenance";
import { estimateTokens, TOKEN_BUDGETS } from "../src/lib/tokens";

const SITE_DIR = fileURLToPath(new URL("..", import.meta.url));
const REPO_ROOT = resolve(SITE_DIR, "..", "..");

export interface SourceCounts {
  bundles: number;
  skills: number;
  ungrouped: number;
  vendors: number;
}

/** Count packages, skills and vendors straight from the repository sources. */
export function sourceCounts(repoRoot: string): SourceCounts {
  const bundles = parse(readFileSync(join(repoRoot, "bundles.yaml"), "utf8")) as {
    groups?: Record<string, unknown>;
    ungrouped?: unknown[];
  };
  const vendors = parse(readFileSync(join(repoRoot, "vendors.yaml"), "utf8")) as {
    vendors?: unknown[];
  };
  const skillsDir = join(repoRoot, "skills");
  const skills = readdirSync(skillsDir).filter((name) =>
    existsSync(join(skillsDir, name, "SKILL.md")),
  );
  return {
    bundles: Object.keys(bundles.groups ?? {}).length,
    skills: skills.length,
    ungrouped: (bundles.ungrouped ?? []).length,
    vendors: (vendors.vendors ?? []).length,
  };
}

function walk(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? walk(path) : [path];
  });
}

/** Site-relative path with forward slashes. */
function sitePath(dist: string, file: string): string {
  return relative(dist, file).split(sep).join("/");
}

/** Provenance fields missing or malformed in a plain-text artifact. */
export function provenanceProblems(text: string): string[] {
  const problems: string[] = [];
  if (!/^schema_version: \d+$/m.test(text)) problems.push("schema_version");
  if (!/^version: \S+$/m.test(text)) problems.push("version");
  if (!/^commit_sha: [0-9a-f]{40}$/m.test(text)) problems.push("commit_sha");
  const channel = /^channel: (\S+)$/m.exec(text)?.[1];
  if (!channel || !(CHANNELS as readonly string[]).includes(channel)) problems.push("channel");
  return problems;
}

/**
 * Compare Markdown-sourced HTML pages with .md mirrors. Every docs and skill
 * page must declare an alternate that exists; every mirror must be declared by
 * exactly one page.
 */
export function markdownParityProblems(
  pages: { path: string; html: string }[],
  mirrors: string[],
  base: string,
): string[] {
  const problems: string[] = [];
  const declared = new Map<string, string>();
  for (const page of pages) {
    const href = /<link rel="alternate" type="text\/markdown" href="([^"]+)"/.exec(page.html)?.[1];
    const sourced = /^(docs|skills)\/(.+\/)?index\.html$/.test(page.path);
    const isCatalogIndex = page.path === "skills/index.html";
    if (!href) {
      if (sourced && !isCatalogIndex) problems.push(`${page.path} has no Markdown alternate`);
      continue;
    }
    const mirror = href.startsWith(base) ? href.slice(base.length) : href.replace(/^\/+/, "");
    const owner = declared.get(mirror);
    if (owner) problems.push(`${mirror} is declared by ${owner} and ${page.path}`);
    declared.set(mirror, page.path);
    if (!mirrors.includes(mirror)) problems.push(`${page.path} points to missing ${mirror}`);
  }
  for (const mirror of mirrors) {
    if (!declared.has(mirror)) problems.push(`${mirror} has no HTML page`);
  }
  return problems;
}

/**
 * Every same-site href must reach a built file, and every fragment must name
 * an id on the target page. Lychee's offline pass in CI checks files only.
 */
export function internalLinkProblems(
  pages: { path: string; html: string }[],
  files: string[],
  base: string,
): string[] {
  const fileSet = new Set(files);
  const ids = new Map(
    pages.map((page) => [
      page.path,
      new Set([...page.html.matchAll(/\sid="([^"]+)"/g)].map((match) => match[1] ?? "")),
    ]),
  );
  const resolveFile = (path: string): string | undefined => {
    if (path === "" || path.endsWith("/"))
      return fileSet.has(`${path}index.html`) ? `${path}index.html` : undefined;
    if (fileSet.has(path)) return path;
    return fileSet.has(`${path}/index.html`) ? `${path}/index.html` : undefined;
  };
  const problems = new Set<string>();
  for (const page of pages) {
    for (const [, raw] of page.html.matchAll(/\s(?:href|src)="([^"]+)"/g)) {
      const href = (raw ?? "").replace(/&amp;/g, "&");
      if (/^([a-z][a-z\d+.-]*:|\/\/)/i.test(href)) continue;
      const hashAt = href.indexOf("#");
      const target = (hashAt === -1 ? href : href.slice(0, hashAt)).split("?")[0] ?? "";
      const fragment = hashAt === -1 ? "" : decodeURIComponent(href.slice(hashAt + 1));
      let path: string;
      if (target === "") {
        path = page.path;
      } else if (target.startsWith("/")) {
        if (!target.startsWith(base)) {
          problems.add(`${page.path}: ${href} is outside the base ${base}`);
          continue;
        }
        path = target.slice(base.length);
      } else {
        const dir = page.path.includes("/")
          ? page.path.slice(0, page.path.lastIndexOf("/") + 1)
          : "";
        path = new URL(target, `https://site.invalid/${dir}`).pathname.slice(1);
      }
      const file = target === "" ? page.path : resolveFile(path);
      if (!file) {
        problems.add(`${page.path}: ${href} does not resolve to a built file`);
        continue;
      }
      if (fragment && file.endsWith(".html") && !ids.get(file)?.has(fragment)) {
        problems.add(`${page.path}: ${href} names a missing fragment`);
      }
    }
  }
  return [...problems];
}

const LEAKED_SYNTAX =
  /\b(class:list|set:html|client:(load|idle|visible)|Astro\.props)\b|\{\s*\w+\.map\(/;

export function verify(dist: string, repoRoot: string, base: string): string[] {
  const problems: string[] = [];
  const read = (path: string): string => readFileSync(join(dist, path), "utf8");
  const files = walk(dist).map((file) => sitePath(dist, file));

  for (const [path, budget] of Object.entries(TOKEN_BUDGETS)) {
    if (!files.includes(path)) {
      problems.push(`${path} is missing`);
      continue;
    }
    const text = read(path);
    const tokens = estimateTokens(text);
    if (tokens > budget) problems.push(`${path} is ~${tokens} tokens; budget ${budget}`);
    for (const field of provenanceProblems(text)) {
      problems.push(`${path} provenance: ${field} missing or invalid`);
    }
  }

  const counts = sourceCounts(repoRoot);
  const parsed = catalogSchema.safeParse(JSON.parse(read("catalog.json")));
  if (!parsed.success) {
    problems.push(`catalog.json fails its schema: ${parsed.error.message}`);
  } else {
    const catalog = parsed.data;
    if (catalog.commit_sha === "unknown") problems.push("catalog.json commit_sha is unknown");
    const expected: [string, number, number][] = [
      ["bundles", catalog.counts.bundles, counts.bundles],
      ["bundles[]", catalog.bundles.length, counts.bundles],
      ["skills", catalog.counts.skills, counts.skills],
      ["skills[]", catalog.skills.length, counts.skills],
      ["ungrouped_skills", catalog.counts.ungrouped_skills, counts.ungrouped],
      ["ungrouped[]", catalog.ungrouped.length, counts.ungrouped],
      ["vendors", catalog.counts.vendors, counts.vendors],
      ["vendors[]", catalog.vendors.length, counts.vendors],
    ];
    for (const [field, actual, source] of expected) {
      if (actual !== source)
        problems.push(`catalog.json ${field} is ${actual}; sources say ${source}`);
    }
  }
  const sentence = `The catalog has ${counts.bundles} packages (bundles) and ${counts.skills} first-party skills; ${counts.ungrouped} of those skills`;
  if (!read("llms.txt").includes(sentence))
    problems.push("llms.txt count sentence disagrees with the sources");
  const skillsPage = read("skills/index.html");
  if (!skillsPage.includes(`data-skill-count="${counts.skills}"`)) {
    problems.push("skills/index.html count disagrees with the sources");
  }
  const cards = skillsPage.match(/<li class="card"[^>]*data-skill=/g)?.length ?? 0;
  if (cards !== counts.skills)
    problems.push(`skills/index.html has ${cards} cards; sources say ${counts.skills}`);

  const htmlFiles = files.filter((file) => file.endsWith(".html"));
  const pages = htmlFiles.map((path) => ({ path, html: read(path) }));
  const mirrors = files.filter((file) => file.endsWith(".md"));
  problems.push(...markdownParityProblems(pages, mirrors, base));
  problems.push(...internalLinkProblems(pages, files, base));

  for (const page of pages) {
    const text = page.html.replace(/<(script|style|pre|code)\b[\s\S]*?<\/\1>/g, "");
    if (LEAKED_SYNTAX.test(text)) problems.push(`${page.path} contains unrendered Astro syntax`);
  }
  return problems;
}

if (import.meta.main) {
  const dist = resolve(process.argv[2] ?? join(SITE_DIR, "dist"));
  const rawBase = process.env.ASTRO_BASE?.trim() || "/ai-skills/";
  const base = rawBase.endsWith("/") ? rawBase : `${rawBase}/`;
  const problems = verify(dist, REPO_ROOT, base);
  if (problems.length > 0) {
    console.error(`Agent artifact check failed (${problems.length}):`);
    for (const problem of problems) console.error(`  - ${problem}`);
    process.exit(1);
  }
  const counts = sourceCounts(REPO_ROOT);
  console.log(
    `Agent artifacts OK: ${counts.bundles} packages, ${counts.skills} skills, ${counts.vendors} vendors; budgets, provenance, Markdown parity and internal links hold.`,
  );
}
