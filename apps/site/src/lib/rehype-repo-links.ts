import { existsSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import type { Element, Root, RootContent } from "hast";
import type { VFile } from "vfile";
import { githubUrl, joinBase, siteRouteForRepoPath } from "./routes";

/** apps/site/src/lib -> repository root. */
const DEFAULT_REPO_ROOT = fileURLToPath(new URL("../../../../", import.meta.url));

export interface RepoLinkOptions {
  /** Site base path, for example `/ai-skills/`. */
  base: string;
  /** Absolute repository root. */
  repoRoot?: string;
}

/**
 * Resolve one authored href from a repository Markdown file. Published docs
 * and skills become site routes; every other repository path becomes a GitHub
 * URL. External, fragment-only and unresolvable hrefs return null.
 */
export function resolveRepoHref(
  href: string,
  sourceFile: string | undefined,
  options: Required<RepoLinkOptions>,
): string | null {
  if (!href || !sourceFile || href.startsWith("#") || href.startsWith("//")) return null;
  if (/^[a-z][a-z\d+.-]*:/i.test(href)) return null;
  const hashAt = href.indexOf("#");
  const target = (hashAt === -1 ? href : href.slice(0, hashAt)).split("?")[0] ?? "";
  const fragment = hashAt === -1 ? "" : href.slice(hashAt);
  if (!target) return null;
  const absolute = target.startsWith("/")
    ? path.join(options.repoRoot, target)
    : path.resolve(path.dirname(sourceFile), target);
  const repoPath = path.relative(options.repoRoot, absolute).split(path.sep).join("/");
  if (!repoPath || repoPath.startsWith("..") || path.isAbsolute(repoPath)) return null;
  const route = siteRouteForRepoPath(repoPath);
  if (route !== null) return `${joinBase(options.base, route)}${fragment}`;
  const isDirectory =
    target.endsWith("/") || (existsSync(absolute) && statSync(absolute).isDirectory());
  return `${githubUrl(repoPath, isDirectory)}${fragment}`;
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
