/**
 * Post-build gate for the built site and its agent-facing artifacts in dist/.
 *
 * Checks (every problem is reported, then the script exits 1):
 * - token budgets for llms.txt and the task packets (estimate: characters / 4);
 * - the provenance stamp on llms.txt, the packets and catalog.json, which must
 *   equal this build's version, commit and channel (no stale stamps);
 * - catalog.json against its schema and against the published
 *   catalog.schema.json, and its counts against ai-skills.yaml and skills/*\/SKILL.md, plus the count sentence in llms.txt
 *   and the count on the skills page;
 * - 1:1 parity between Markdown-sourced HTML routes and their .md mirrors: each
 *   page's alternate must name its own mirror, and each mirror must be
 *   non-empty with the same title as its page;
 * - every same-site link and fragment in the HTML, the .md mirrors, llms.txt
 *   and the packets resolves inside the deployment base;
 * - no unrendered Astro syntax in the HTML.
 *
 * Usage: bun scripts/verify-agent-artifacts.ts [dist-dir]
 * ASTRO_BASE must match the build (default /ai-skills/). SITE_COMMIT_SHA and
 * SITE_CHANNEL override the expected stamp exactly as they do for the build.
 * The repository ADRs forbid authored JavaScript, so this gate is TypeScript
 * run by Bun.
 */
import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { parse } from "yaml";
import { projectVersion } from "../src/lib/catalog";
import { z } from "astro/zod";
import { catalogJsonSchema, catalogSchema } from "../src/lib/catalog-json";
import {
  htmlLinkAttributes,
  inlineDestinations,
  maskMarkdownCode,
  unescapeMarkdownDestination,
} from "../src/lib/markdown-code";
import { rewriteMirrorLinks } from "../src/lib/markdown-mirror";
import { markdownTitle } from "../src/lib/markdown-text";
import { CHANNELS, resolveProvenance, type Provenance } from "../src/lib/provenance";
import { markdownRoute, PRODUCTION_BASE, SITE_ORIGIN } from "../src/lib/routes";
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
  const manifest = parse(readFileSync(join(repoRoot, "ai-skills.yaml"), "utf8")) as {
    packages: { "x-legacy-ungrouped"?: boolean; capabilities: unknown[] }[];
    vendors: unknown[];
  };
  const skillsDir = join(repoRoot, "skills");
  const skills = readdirSync(skillsDir).filter((name) =>
    existsSync(join(skillsDir, name, "SKILL.md")),
  );
  return {
    bundles: manifest.packages.filter((entry) => !entry["x-legacy-ungrouped"]).length,
    skills: skills.length,
    ungrouped:
      manifest.packages.find((entry) => entry["x-legacy-ungrouped"])?.capabilities.length ?? 0,
    vendors: manifest.vendors.length,
  };
}

/** The stamp this build must carry: pyproject version plus the checkout's provenance. */
export function expectedProvenance(repoRoot: string): Provenance {
  return resolveProvenance(projectVersion(readFileSync(join(repoRoot, "pyproject.toml"), "utf8")));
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

/** Read the four stamp fields from a plain-text artifact. */
export function readStamp(text: string): Partial<Record<keyof Provenance, string>> {
  return {
    schema_version: /^schema_version: (\S+)$/m.exec(text)?.[1],
    version: /^version: (\S+)$/m.exec(text)?.[1],
    commit_sha: /^commit_sha: (\S+)$/m.exec(text)?.[1],
    channel: /^channel: (\S+)$/m.exec(text)?.[1],
  };
}

/**
 * Stamp fields that are missing, malformed or different from this build.
 * A stamp from an older build (a stale commit_sha or version) is rejected.
 */
export function provenanceProblems(
  stamp: Partial<Record<keyof Provenance, string | number>>,
  expected?: Provenance,
): string[] {
  const problems: string[] = [];
  const value = (name: keyof Provenance): string =>
    stamp[name] === undefined ? "" : String(stamp[name]);
  if (!/^\d+$/.test(value("schema_version"))) problems.push("schema_version missing or invalid");
  if (!value("version")) problems.push("version missing");
  if (!/^[0-9a-f]{40}$/.test(value("commit_sha"))) problems.push("commit_sha missing or invalid");
  if (!(CHANNELS as readonly string[]).includes(value("channel"))) {
    problems.push("channel missing or invalid");
  }
  if (expected) {
    for (const name of ["schema_version", "version", "commit_sha", "channel"] as const) {
      const actual = value(name);
      if (actual && actual !== String(expected[name])) {
        problems.push(`${name} is ${actual}; this build is ${expected[name]}`);
      }
    }
  }
  return problems;
}

/** The mirror a Markdown-sourced HTML page must name: docs/x/index.html -> docs/x.md. */
export function expectedMirror(pagePath: string): string {
  return markdownRoute(pagePath.replace(/index\.html$/, ""));
}

/** The HTML page a mirror belongs to: docs.md -> docs/index.html. */
export function mirrorPage(mirror: string): string {
  return `${mirror.replace(/\.md$/, "")}/index.html`;
}

/** Decode the HTML character references Astro and rehype emit in text and attributes. */
export function decodeEntities(text: string): string {
  return text
    .replace(/&#x([\da-f]+);/gi, (match, hex: string) => {
      const code = parseInt(hex, 16);
      return code <= 0x10ffff ? String.fromCodePoint(code) : match;
    })
    .replace(/&#(\d+);/g, (match, decimal: string) => {
      const code = Number(decimal);
      return code <= 0x10ffff ? String.fromCodePoint(code) : match;
    })
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&amp;/g, "&");
}

/** Text of the first <h1>, tags stripped and entities decoded. */
export function htmlTitle(html: string): string {
  const inner = /<h1\b[^>]*>([\s\S]*?)<\/h1>/i.exec(html)?.[1] ?? "";
  return decodeEntities(inner.replace(/<[^>]+>/g, ""))
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Source file of a mirror, relative to the repository root: docs.md is
 * docs/README.md, a directory index is its README, and a skill is its SKILL.md.
 */
export function mirrorSource(mirror: string, repoRoot: string): string | undefined {
  const skill = /^skills\/([^/]+)\.md$/.exec(mirror);
  if (skill) return `skills/${skill[1]}/SKILL.md`;
  if (mirror === "docs.md") return "docs/README.md";
  const doc = /^docs\/(.+)\.md$/.exec(mirror)?.[1];
  if (!doc) return undefined;
  return [`docs/${doc}.md`, `docs/${doc}/README.md`].find((path) =>
    existsSync(join(repoRoot, path)),
  );
}

/**
 * The text a mirror must contain: its source file with the mirror link
 * rewrites applied, and nothing else changed.
 */
export function expectedMirrorText(
  mirror: string,
  repoRoot: string,
  base: string,
): string | undefined {
  const source = mirrorSource(mirror, repoRoot);
  if (!source) return undefined;
  const file = join(repoRoot, source);
  return rewriteMirrorLinks(readFileSync(file, "utf8"), file, { base, repoRoot });
}

/** Title of a mirror: its first H1, after any frontmatter. */
export function mirrorTitle(markdown: string): string {
  const body = markdown.replace(/^---\n[\s\S]*?\n---\n/, "");
  return markdownTitle(body, "");
}

/**
 * Compare Markdown-sourced HTML pages with .md mirrors. Every docs and skill
 * page must declare its own mirror as the alternate; every mirror must be
 * declared by exactly one page, be non-empty, share that page's title and,
 * when `expectedText` knows its source, equal that source after the mirror
 * link rewrites (so truncation or lost frontmatter fails).
 */
export function markdownParityProblems(
  pages: { path: string; html: string }[],
  mirrors: Map<string, string>,
  base: string,
  expectedText: (mirror: string) => string | undefined = () => undefined,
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
    const mirror = href.startsWith(base) ? href.slice(base.length) : href;
    const expected = expectedMirror(page.path);
    if (mirror !== expected) {
      problems.push(`${page.path} names ${href} as its alternate; expected ${base}${expected}`);
    }
    const owner = declared.get(mirror);
    if (owner) problems.push(`${mirror} is declared by ${owner} and ${page.path}`);
    declared.set(mirror, page.path);
    const text = mirrors.get(mirror);
    if (text === undefined) {
      problems.push(`${page.path} points to missing ${mirror}`);
      continue;
    }
    if (!text.trim()) {
      problems.push(`${mirror} is empty`);
      continue;
    }
    const pageTitle = htmlTitle(page.html);
    const title = mirrorTitle(text);
    if (title !== pageTitle) {
      problems.push(`${mirror} title "${title}" differs from ${page.path} title "${pageTitle}"`);
    }
    const expectedBody = expectedText(mirror);
    if (expectedBody !== undefined && text !== expectedBody) {
      problems.push(`${mirror} differs from its source after link rewrites`);
    }
  }
  for (const mirror of mirrors.keys()) {
    if (!declared.has(mirror)) problems.push(`${mirror} has no HTML page`);
  }
  return problems;
}

/** Result of resolving one same-site reference against the built output. */
export type LinkResolution =
  | { kind: "external" }
  | { kind: "file"; file: string; fragment: string }
  | { kind: "problem"; problem: string };

/**
 * Resolve an href found in `fromPath` the way a browser would, against a URL
 * that includes the deployment base, then map it onto dist/. Links that leave
 * the base, use malformed escapes or reach no built file are problems.
 * Absolute production URLs are checked against this build too.
 */
export function resolveSiteLink(
  href: string,
  fromPath: string,
  files: Set<string>,
  base: string,
): LinkResolution {
  const raw = href.replace(/&amp;/g, "&");
  let local = raw;
  if (/^([a-z][a-z\d+.-]*:|\/\/)/i.test(raw)) {
    // Absolute and protocol-relative URLs: resolve against the site origin
    // first, so same-site links are checked rather than treated as external.
    let absolute: URL;
    try {
      absolute = new URL(raw, SITE_ORIGIN);
    } catch {
      return { kind: "problem", problem: `${href} is not a valid URL` };
    }
    if (absolute.origin !== SITE_ORIGIN) return { kind: "external" };
    if (!absolute.pathname.startsWith(PRODUCTION_BASE)) {
      return {
        kind: "problem",
        problem: `${href} resolves outside the base ${PRODUCTION_BASE}`,
      };
    }
    const rest = `${absolute.pathname.slice(PRODUCTION_BASE.length)}${absolute.search}${absolute.hash}`;
    local = `${base}${rest}`;
  }
  const origin = "https://site.invalid";
  let url: URL;
  try {
    url = new URL(local, `${origin}${base}${fromPath}`);
  } catch {
    return { kind: "problem", problem: `${href} is not a valid URL` };
  }
  if (url.origin !== origin || !url.pathname.startsWith(base)) {
    return { kind: "problem", problem: `${href} resolves outside the base ${base}` };
  }
  let path: string;
  let fragment: string;
  try {
    path = url.pathname
      .slice(base.length)
      .split("/")
      .map((segment) => decodeURIComponent(segment))
      .join("/");
    fragment = decodeURIComponent(url.hash.slice(1));
  } catch {
    return { kind: "problem", problem: `${href} has a malformed percent escape` };
  }
  const candidates =
    path === "" || path.endsWith("/") ? [`${path}index.html`] : [path, `${path}/index.html`];
  const file = candidates.find((candidate) => files.has(candidate));
  return file
    ? { kind: "file", file, fragment }
    : { kind: "problem", problem: `${href} does not resolve to a built file` };
}

function fragmentIds(html: string): Set<string> {
  return new Set(
    [...html.matchAll(/\sid="([^"]+)"/g)].map((match) => decodeEntities(match[1] ?? "")),
  );
}

/**
 * Check a set of references from one file. A fragment is verified against the
 * ids of the target HTML page; for a .md mirror target, including a mirror's
 * own `#fragment` links, against the ids of the mirror's HTML page.
 */
function referenceProblems(
  fromPath: string,
  hrefs: string[],
  files: Set<string>,
  base: string,
  ids: (file: string) => Set<string>,
): string[] {
  const problems: string[] = [];
  for (const href of hrefs) {
    const result = resolveSiteLink(href, fromPath, files, base);
    if (result.kind === "problem") problems.push(`${fromPath}: ${result.problem}`);
    if (result.kind !== "file" || !result.fragment) continue;
    const page = result.file.endsWith(".md")
      ? mirrorPage(result.file)
      : result.file.endsWith(".html")
        ? result.file
        : undefined;
    if (page && !ids(page).has(result.fragment)) {
      problems.push(`${fromPath}: ${href} names a missing fragment`);
    }
  }
  return problems;
}

/** Every same-site href and src in the HTML must resolve, fragments included. */
export function internalLinkProblems(
  pages: { path: string; html: string }[],
  files: string[],
  base: string,
): string[] {
  const fileSet = new Set(files);
  const idMap = new Map(pages.map((page) => [page.path, fragmentIds(page.html)]));
  const problems = new Set<string>();
  for (const page of pages) {
    const hrefs = htmlLinkAttributes(page.html)
      .map((attr) => decodeEntities(attr.value))
      .filter((href) => !href.startsWith("#") || href.length > 1);
    for (const problem of referenceProblems(
      page.path,
      hrefs,
      fileSet,
      base,
      (file) => idMap.get(file) ?? new Set(),
    )) {
      problems.add(problem);
    }
  }
  return [...problems];
}

/**
 * Link targets in a Markdown or plain-text artifact: inline links, reference
 * definitions, HTML attributes and bare production URLs. Fenced code and
 * inline code spans (the same masker the mirror rewriter uses) are skipped, so
 * literal examples are never checked. Fragment-only links stay: they are
 * checked against the page.
 */
function blankRanges(text: string, ranges: { start: number; end: number }[]): string {
  if (ranges.length === 0) return text;
  const sorted = [...ranges].sort((a, b) => a.start - b.start);
  let out = "";
  let cursor = 0;
  for (const { start, end } of sorted) {
    if (end <= cursor) continue;
    const from = Math.max(start, cursor);
    out += text.slice(cursor, from) + " ".repeat(end - from);
    cursor = end;
  }
  return out + text.slice(cursor);
}

export function artifactHrefs(text: string): string[] {
  const prose = maskMarkdownCode(text).masked;
  const parsedRanges: { start: number; end: number }[] = [];
  const inline = inlineDestinations(prose);
  for (const { start, end } of inline) {
    parsedRanges.push({ start, end });
  }
  const referenceMatches = [
    ...prose.matchAll(/^ {0,3}\[[^\]\n]+\]:[ \t]*(<[^>\n]*>|\S+)(?=\s|$)/gm),
  ];
  for (const match of referenceMatches) {
    if (match.index !== undefined) {
      parsedRanges.push({ start: match.index, end: match.index + match[0].length });
    }
  }
  const htmlAttrs = htmlLinkAttributes(prose);
  for (const attr of htmlAttrs) {
    parsedRanges.push({ start: attr.attrStart, end: attr.attrEnd });
  }
  const bareScanText = blankRanges(prose, parsedRanges);
  const hrefs = [
    ...inline.map(({ raw }) => unescapeMarkdownDestination(raw)),
    ...referenceMatches.map((match) => unescapeMarkdownDestination(match[1] ?? "")),
    ...htmlAttrs.map((attr) => decodeEntities(attr.value)),
    ...[...bareScanText.matchAll(/https:\/\/lgtm-hq\.github\.io\/ai-skills\/[^\s)>"'`]*/g)].map(
      (match) => match[0].replace(/[.,;:]+$/, ""),
    ),
  ];
  return [...new Set(hrefs.filter((href) => href && href !== "#"))];
}

/** Same-site links in the .md mirrors, llms.txt and the packets must resolve. */
export function artifactLinkProblems(
  artifacts: Map<string, string>,
  pages: { path: string; html: string }[],
  files: string[],
  base: string,
): string[] {
  const fileSet = new Set(files);
  const idMap = new Map(pages.map((page) => [page.path, fragmentIds(page.html)]));
  const problems: string[] = [];
  for (const [path, text] of artifacts) {
    problems.push(
      ...referenceProblems(
        path,
        artifactHrefs(text),
        fileSet,
        base,
        (file) => idMap.get(file) ?? new Set(),
      ),
    );
  }
  return problems;
}

/**
 * Check the published catalog.schema.json: it must parse, equal the schema
 * generated from the source, and accept the published catalog.json, so the
 * endpoint consumers validate against is the one the gate trusts.
 */
export function publishedSchemaProblems(schemaText: string, catalog: unknown): string[] {
  let schema: Record<string, unknown>;
  try {
    schema = JSON.parse(schemaText) as Record<string, unknown>;
  } catch {
    return ["catalog.schema.json is not valid JSON"];
  }
  const problems: string[] = [];
  if (JSON.stringify(schema) !== JSON.stringify(catalogJsonSchema())) {
    problems.push("catalog.schema.json differs from the schema generated from the source");
  }
  let validator: z.ZodType;
  try {
    validator = z.fromJSONSchema(schema as Parameters<typeof z.fromJSONSchema>[0]);
  } catch (error: unknown) {
    const reason = error instanceof Error ? error.message : String(error);
    return [...problems, `catalog.schema.json is not a usable JSON Schema: ${reason}`];
  }
  const result = validator.safeParse(catalog);
  if (!result.success) {
    problems.push(`catalog.json fails the published catalog.schema.json: ${result.error.message}`);
  }
  return problems;
}

const LEAKED_SYNTAX =
  /\b(class:list|set:html|client:(load|idle|visible)|Astro\.props)\b|\{\s*\w+\.map\(/;

export function verify(
  dist: string,
  repoRoot: string,
  base: string,
  expected: Provenance = expectedProvenance(repoRoot),
): string[] {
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
    for (const problem of provenanceProblems(readStamp(text), expected)) {
      problems.push(`${path} provenance: ${problem}`);
    }
  }

  const counts = sourceCounts(repoRoot);
  const catalogJson = JSON.parse(read("catalog.json")) as Record<string, string | number>;
  for (const problem of provenanceProblems(catalogJson, expected)) {
    problems.push(`catalog.json provenance: ${problem}`);
  }
  if (files.includes("catalog.schema.json")) {
    problems.push(...publishedSchemaProblems(read("catalog.schema.json"), catalogJson));
  } else {
    problems.push("catalog.schema.json is missing");
  }
  const parsed = catalogSchema.safeParse(catalogJson);
  if (!parsed.success) {
    problems.push(`catalog.json fails its schema: ${parsed.error.message}`);
  } else {
    const catalog = parsed.data;
    const pairs: [string, number, number][] = [
      ["bundles", catalog.counts.bundles, counts.bundles],
      ["bundles[]", catalog.bundles.length, counts.bundles],
      ["skills", catalog.counts.skills, counts.skills],
      ["skills[]", catalog.skills.length, counts.skills],
      ["ungrouped_skills", catalog.counts.ungrouped_skills, counts.ungrouped],
      ["ungrouped[]", catalog.ungrouped.length, counts.ungrouped],
      ["vendors", catalog.counts.vendors, counts.vendors],
      ["vendors[]", catalog.vendors.length, counts.vendors],
    ];
    for (const [field, actual, source] of pairs) {
      if (actual !== source) {
        problems.push(`catalog.json ${field} is ${actual}; sources say ${source}`);
      }
    }
  }
  const sentence = `The catalog has ${counts.bundles} packages (bundles) and ${counts.skills} first-party skills; ${counts.ungrouped} of those skills`;
  if (!read("llms.txt").includes(sentence)) {
    problems.push("llms.txt count sentence disagrees with the sources");
  }
  const skillsPage = read("skills/index.html");
  if (!skillsPage.includes(`data-skill-count="${counts.skills}"`)) {
    problems.push("skills/index.html count disagrees with the sources");
  }
  const cards = skillsPage.match(/<li class="card"[^>]*data-skill=/g)?.length ?? 0;
  if (cards !== counts.skills) {
    problems.push(`skills/index.html has ${cards} cards; sources say ${counts.skills}`);
  }

  const pages = files
    .filter((file) => file.endsWith(".html"))
    .map((path) => ({ path, html: read(path) }));
  const mirrors = new Map(
    files.filter((file) => file.endsWith(".md")).map((path) => [path, read(path)]),
  );
  problems.push(
    ...markdownParityProblems(pages, mirrors, base, (mirror) =>
      expectedMirrorText(mirror, repoRoot, base),
    ),
  );
  problems.push(...internalLinkProblems(pages, files, base));
  const artifacts = new Map(mirrors);
  for (const path of Object.keys(TOKEN_BUDGETS)) {
    if (files.includes(path)) artifacts.set(path, read(path));
  }
  problems.push(...artifactLinkProblems(artifacts, pages, files, base));

  for (const page of pages) {
    const text = page.html.replace(/<(script|style|pre|code)\b[\s\S]*?<\/\1>/g, "");
    if (LEAKED_SYNTAX.test(text)) problems.push(`${page.path} contains unrendered Astro syntax`);
  }
  return problems;
}

if (import.meta.main) {
  const dist = resolve(process.argv[2] ?? join(SITE_DIR, "dist"));
  const rawBase = process.env.ASTRO_BASE?.trim() || PRODUCTION_BASE;
  const base = rawBase.endsWith("/") ? rawBase : `${rawBase}/`;
  const expected = expectedProvenance(REPO_ROOT);
  const problems = verify(dist, REPO_ROOT, base, expected);
  if (problems.length > 0) {
    console.error(`Site artifact check failed (${problems.length}):`);
    for (const problem of problems) console.error(`  - ${problem}`);
    process.exit(1);
  }
  const counts = sourceCounts(REPO_ROOT);
  console.log(
    `Site artifacts OK at ${expected.version} (${expected.commit_sha.slice(0, 12)}, ${expected.channel}): ` +
      `${counts.bundles} packages, ${counts.skills} skills, ${counts.vendors} vendors; budgets, ` +
      "provenance, Markdown parity and links hold.",
  );
}
