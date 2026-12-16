import { existsSync } from "node:fs";
import path from "node:path";
import {
  formatMarkdownDestination,
  maskMarkdownCode,
  rewriteDestinations,
  unescapeMarkdownDestination,
} from "./markdown-code";
import { resolveMirrorHref, type RepoLinkOptions } from "./rehype-repo-links";

/**
 * Repository root for build-time endpoints. Astro runs from apps/site, and the
 * bundled endpoint code cannot rely on its own module URL.
 */
export function siteRepoRoot(cwd: string = process.cwd()): string {
  const root = path.resolve(cwd, "..", "..");
  if (!existsSync(path.join(root, "bundles.yaml"))) {
    throw new Error(`Expected the repository root at ${root}; run the build from apps/site`);
  }
  return root;
}

const REFERENCE = /^( {0,3}\[[^\]\n]+\]:[ \t]*)(<[^>\n]*>|\S+)/gm;
const HTML_ATTRIBUTE = /\b(href|src)(\s*=\s*)(?:"([^"]+)"|'([^']+)')/g;

/**
 * Rewrite the relative links of a repository Markdown file for its mirror.
 *
 * The mirror is the source text with only link targets changed: links to
 * published docs and skills point at their absolute mirror path (for example
 * `/ai-skills/docs/glossary.md`), and other repository paths point at GitHub.
 * Absolute mirror paths resolve from any mirror URL, including mirrors of a
 * directory README such as `/docs.md`. Fenced code and inline code spans,
 * including spans that cross line breaks, are left exactly as written.
 */
export function rewriteMirrorLinks(
  markdown: string,
  sourceFile: string,
  options: Required<RepoLinkOptions>,
): string {
  const rewriteMarkdown = (href: string): string => {
    const wasBracketed = href.startsWith("<") && href.endsWith(">");
    const decoded = unescapeMarkdownDestination(href);
    const next = resolveMirrorHref(decoded, sourceFile, options);
    return next === null ? href : formatMarkdownDestination(next, wasBracketed);
  };
  const rewriteHtml = (value: string): string =>
    resolveMirrorHref(value, sourceFile, options) ?? value;
  const { masked, unmask } = maskMarkdownCode(markdown);
  const withReferences = masked.replace(
    REFERENCE,
    (_, label: string, target: string) => `${label}${rewriteMarkdown(target)}`,
  );
  const rewritten = rewriteDestinations(withReferences, rewriteMarkdown).replace(
    HTML_ATTRIBUTE,
    (
      _,
      name: string,
      eq: string,
      doubleQuoted: string | undefined,
      singleQuoted: string | undefined,
    ) => {
      const quote = doubleQuoted !== undefined ? '"' : "'";
      const value = doubleQuoted ?? singleQuoted ?? "";
      return `${name}${eq}${quote}${rewriteHtml(value)}${quote}`;
    },
  );
  return unmask(rewritten);
}
