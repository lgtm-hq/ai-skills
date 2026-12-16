import { existsSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { Element, Root, RootContent } from "hast";
import type { VFile } from "vfile";
import { githubUrl, joinBase, markdownRoute, siteRouteForRepoPath } from "./routes";

/** apps/site/src/lib -> repository root. */
const DEFAULT_REPO_ROOT = fileURLToPath(new URL("../../../../", import.meta.url));

export interface RepoLinkOptions {
  /** Site base path, for example `/ai-skills/`. */
  base: string;
  /** Absolute repository root. */
  repoRoot?: string;
}

/** Where an authored repository link points. `suffix` keeps its query and fragment. */
export type RepoTarget =
  | { kind: "site"; route: string; suffix: string }
  | { kind: "github"; url: string; suffix: string };

/**
 * Resolve one authored href from a repository Markdown file. Published docs
 * and skills resolve to their site route; every other repository path
 * resolves to GitHub. External, fragment-only and unresolvable hrefs return
 * null and stay as written.
 */
export function resolveRepoTarget(
  href: string,
  sourceFile: string | undefined,
  repoRoot: string,
): RepoTarget | null {
  if (!href || !sourceFile || href.startsWith("#") || href.startsWith("//")) return null;
  if (/^[a-z][a-z\d+.-]*:/i.test(href)) return null;
  const suffixAt = href.search(/[?#]/);
  const target = suffixAt === -1 ? href : href.slice(0, suffixAt);
  const suffix = suffixAt === -1 ? "" : href.slice(suffixAt);
  if (!target) return null;
  const absolute = target.startsWith("/")
    ? path.join(repoRoot, target)
    : path.resolve(path.dirname(sourceFile), target);
  const repoPath = path.relative(repoRoot, absolute).split(path.sep).join("/");
  if (repoPath.startsWith("..") || path.isAbsolute(repoPath)) return null;
  // The repository root itself has no site page; send it to the repository.
  if (!repoPath) return { kind: "github", url: githubUrl("", true), suffix };
  const route = siteRouteForRepoPath(repoPath);
  if (route !== null) return { kind: "site", route, suffix };
  const isDirectory =
    target.endsWith("/") || (existsSync(absolute) && statSync(absolute).isDirectory());
  return { kind: "github", url: githubUrl(repoPath, isDirectory), suffix };
}

/** Rewritten href for rendered HTML: site routes or GitHub URLs. */
export function resolveRepoHref(
  href: string,
  sourceFile: string | undefined,
  options: Required<RepoLinkOptions>,
): string | null {
  const target = resolveRepoTarget(href, sourceFile, options.repoRoot);
  if (!target) return null;
  return target.kind === "site"
    ? `${joinBase(options.base, target.route)}${target.suffix}`
    : `${target.url}${target.suffix}`;
}

/** Rewritten href for a Markdown mirror: other mirrors or GitHub URLs. */
export function resolveMirrorHref(
  href: string,
  sourceFile: string | undefined,
  options: Required<RepoLinkOptions>,
): string | null {
  const target = resolveRepoTarget(href, sourceFile, options.repoRoot);
  if (!target) return null;
  return target.kind === "site"
    ? `${joinBase(options.base, markdownRoute(target.route))}${target.suffix}`
    : `${target.url}${target.suffix}`;
}

function visitElements(node: Root | RootContent, visit: (element: Element) => void): void {
  if (node.type === "element") visit(node);
  if ("children" in node) {
    for (const child of node.children) visitElements(child, visit);
  }
}

/**
 * Rehype plugin: rewrite repository-relative links and images in rendered
 * Markdown, so the site never copies content and never links to a page it
 * does not publish.
 */
export function rehypeRepoLinks(options: RepoLinkOptions) {
  const resolved = { base: options.base, repoRoot: options.repoRoot ?? DEFAULT_REPO_ROOT };
  return (tree: Root, file: VFile): void => {
    const sourceFile = file.path || file.history[0];
    visitElements(tree, (element) => {
      const attribute = element.tagName === "a" ? "href" : element.tagName === "img" ? "src" : "";
      const value = attribute ? element.properties[attribute] : undefined;
      if (typeof value !== "string") return;
      const next = resolveRepoHref(value, sourceFile, resolved);
      if (next === null) return;
      element.properties[attribute] =
        attribute === "src" ? next.replace(/\/(blob|tree)\//, "/raw/") : next;
    });
  };
}
