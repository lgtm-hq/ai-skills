import { existsSync } from "node:fs";
import path from "node:path";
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

const FENCE = /^ {0,3}(`{3,}|~{3,})/;
const INLINE_LINK = /\]\(\s*(<[^>\n]*>|[^\s)]+)((?:\s+(?:"[^"\n]*"|'[^'\n]*'|\([^)\n]*\)))?\s*)\)/g;
const REFERENCE = /^( {0,3}\[[^\]\n]+\]:[ \t]*)(<[^>\n]*>|\S+)/;
const HTML_ATTRIBUTE = /\b(href|src)="([^"]+)"/g;

/**
 * Replace each code span on a line with a placeholder. As in CommonMark, a
 * span opened by N backticks ends only at the next run of exactly N
 * backticks, so shorter runs inside it stay literal. An unmatched run is
 * plain text.
 */
export function maskCodeSpans(line: string): { masked: string; spans: string[] } {
  const spans: string[] = [];
  let masked = "";
  let index = 0;
  while (index < line.length) {
    const open = line.indexOf("`", index);
    if (open === -1) {
      masked += line.slice(index);
      break;
    }
    let openEnd = open;
    while (line[openEnd] === "`") openEnd += 1;
    const width = openEnd - open;
    let close = -1;
    let search = openEnd;
    while (search < line.length) {
      const start = line.indexOf("`", search);
      if (start === -1) break;
      let end = start;
      while (line[end] === "`") end += 1;
      if (end - start === width) {
        close = end;
        break;
      }
      search = end;
    }
    if (close === -1) {
      masked += line.slice(index, openEnd);
      index = openEnd;
      continue;
    }
    masked += `${line.slice(index, open)}\uE000${spans.length}\uE001`;
    spans.push(line.slice(open, close));
    index = close;
  }
  return { masked, spans };
}

/**
 * Rewrite the relative links of a repository Markdown file for its mirror.
 *
 * The mirror is the source text with only link targets changed: links to
 * published docs and skills point at their absolute mirror path (for example
 * `/ai-skills/docs/glossary.md`), and other repository paths point at GitHub.
 * Absolute mirror paths resolve from any mirror URL, including mirrors of a
 * directory README such as `/docs.md`. Code blocks and code spans are left as
 * written.
 */
export function rewriteMirrorLinks(
  markdown: string,
  sourceFile: string,
  options: Required<RepoLinkOptions>,
): string {
  const rewrite = (href: string): string => {
    const bare = href.startsWith("<") && href.endsWith(">") ? href.slice(1, -1) : href;
    const next = resolveMirrorHref(bare, sourceFile, options);
    return next === null ? href : href === bare ? next : `<${next}>`;
  };
  let fence: string | null = null;
  return markdown
    .split("\n")
    .map((line) => {
      const open = FENCE.exec(line)?.[1];
      if (fence) {
        if (open && open[0] === fence[0] && open.length >= fence.length) fence = null;
        return line;
      }
      if (open) {
        fence = open;
        return line;
      }
      const { masked, spans } = maskCodeSpans(line);
      const reference = REFERENCE.exec(masked);
      const rewritten = reference
        ? `${reference[1]}${rewrite(reference[2] ?? "")}${masked.slice(reference[0].length)}`
        : masked
            .replace(
              INLINE_LINK,
              (_, target: string, title: string) => `](${rewrite(target)}${title})`,
            )
            .replace(
              HTML_ATTRIBUTE,
              (_, name: string, value: string) => `${name}="${rewrite(value)}"`,
            );
      return rewritten.replace(
        /\uE000(\d+)\uE001/g,
        (_, index: string) => spans[Number(index)] ?? "",
      );
    })
    .join("\n");
}
