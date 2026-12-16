/**
 * Route rules shared by the content loaders, the pages, the agent endpoints and
 * the Markdown link rewriter. Everything here is pure.
 */

export const REPO_SLUG = "lgtm-hq/ai-skills";
export const REPO_URL = `https://github.com/${REPO_SLUG}`;
export const DEFAULT_BRANCH = "main";
export const SITE_ORIGIN = "https://lgtm-hq.github.io";
export const PRODUCTION_BASE = "/ai-skills/";

/** Glob for docs/: working evidence logs stay in the repository only. */
export const DOCS_PATTERN = ["**/*.md", "!research/**", "!parity/probe-log.md"];

/** Whether a path relative to docs/ is published on the site. */
export function isPublishedDoc(rel: string): boolean {
  return (
    rel.toLowerCase().endsWith(".md") &&
    !rel.startsWith("research/") &&
    rel !== "parity/probe-log.md"
  );
}

/**
 * Collection id for a docs/-relative Markdown path. A README becomes the index
 * of its directory; the docs/ README itself becomes `index`.
 */
export function docIdFromPath(rel: string): string {
  const parts = rel.replace(/\.md$/i, "").split("/");
  if (parts.at(-1)?.toLowerCase() === "readme") parts.pop();
  return parts.length > 0 ? parts.join("/").toLowerCase() : "index";
}

/** HTML route, relative to the base, for a doc id. */
export function docRoute(id: string): string {
  return id === "index" ? "docs/" : `docs/${id}/`;
}

/** HTML route, relative to the base, for a skill id. */
export function skillRoute(id: string): string {
  return `skills/${id}/`;
}

/**
 * Raw Markdown mirror for an HTML route: `docs/glossary/` -> `docs/glossary.md`.
 * Mirrors are the source bytes, unchanged. Relative links between sibling docs
 * resolve to other mirrors; links written relative to a directory README (now
 * `docs/adr.md` or `docs/parity.md`) do not, so agents should prefer the
 * absolute URLs in llms.txt and catalog.json.
 */
export function markdownRoute(route: string): string {
  const trimmed = route.replace(/^\/+|\/+$/g, "");
  if (!trimmed) throw new Error("The site root has no Markdown mirror");
  return `${trimmed}.md`;
}

/** Join the configured base and a site path without doubling slashes. */
export function joinBase(base: string, path: string): string {
  const prefix = base.endsWith("/") ? base : `${base}/`;
  return `${prefix}${path.replace(/^\/+/, "")}`;
}

/** Absolute production URL for a site path. */
export function siteUrl(path = ""): string {
  return `${SITE_ORIGIN}${joinBase(PRODUCTION_BASE, path)}`;
}

/** GitHub URL for a repository path on the default branch. */
export function githubUrl(repoPath: string, isDirectory = false): string {
  const kind = isDirectory ? "tree" : "blob";
  const path = repoPath.replace(/^\/+|\/+$/g, "");
  return path ? `${REPO_URL}/${kind}/${DEFAULT_BRANCH}/${path}` : REPO_URL;
}

/** Repository path of a content entry whose filePath is relative to apps/site. */
export function repoPathFromEntry(filePath: string): string {
  return filePath.replace(/^(\.\.\/)+/, "");
}

/**
 * HTML route, relative to the base, for a repository file the site publishes,
 * or null when the file only lives on GitHub.
 */
export function siteRouteForRepoPath(repoPath: string): string | null {
  if (repoPath.startsWith("docs/")) {
    const rel = repoPath.slice("docs/".length);
    return isPublishedDoc(rel) ? docRoute(docIdFromPath(rel)) : null;
  }
  const skill = /^skills\/([^/]+)\/SKILL\.md$/.exec(repoPath);
  return skill?.[1] ? skillRoute(skill[1]) : null;
}
