/**
 * Markdown structure shared by the mirror link rewriter and the artifact gate,
 * so both see the same links and the same literal code.
 *
 * Code blocks (fenced and indented, including inside lists and blockquotes)
 * and inline code spans are identified with the same CommonMark + GFM parser
 * Astro uses (`unified` + `remark-parse` + `remark-gfm`) and replaced with
 * placeholders; `unmask` puts the original source slices back verbatim.
 */
import remarkGfm from "remark-gfm";
import remarkParse from "remark-parse";
import { unified } from "unified";

const OPEN = "";
const CLOSE = "";
const PLACEHOLDER = /(\d+)/g;
const FENCE_OPEN = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const FENCE_CLOSE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;
const FRONTMATTER = /^---[ \t]*\r?\n(?:[\s\S]*?\r?\n)??---[ \t]*(?=\r?\n|$)/;

const MARKDOWN_PARSER = unified().use(remarkParse).use(remarkGfm);

interface MdastNode {
  type?: string;
  position?: {
    start?: { offset?: number };
    end?: { offset?: number };
  };
  children?: MdastNode[];
}

export interface MaskedMarkdown {
  /** The text with code replaced by placeholders. */
  masked: string;
  /** Restore the code in a (possibly rewritten) masked text. */
  unmask: (text: string) => string;
}

/**
 * The fence a line opens, if any. A backtick fence's info string may not
 * contain a backtick, so a line that starts with an inline span such as
 * ```` ```x``` ```` is text, not a fence.
 */
export function openingFence(line: string): string | undefined {
  const match = FENCE_OPEN.exec(line);
  const fence = match?.[1];
  if (!fence) return undefined;
  if (fence.startsWith("`") && (match?.[2] ?? "").includes("`")) return undefined;
  return fence;
}

/**
 * Whether a line closes `fence`: the same character, at least as long, and
 * nothing but whitespace after it, so `~~~text` inside a `~~~md` block stays
 * content.
 */
export function closesFence(line: string, fence: string): boolean {
  const closing = FENCE_CLOSE.exec(line)?.[1];
  return Boolean(closing && closing[0] === fence[0] && closing.length >= fence.length);
}

/** Collect exact source ranges of all `code` and `inlineCode` nodes from an mdast tree. */
function collectCodeRanges(
  node: MdastNode,
  offset: number,
  ranges: { start: number; end: number }[],
): void {
  if (node.type === "code" || node.type === "inlineCode") {
    const start = node.position?.start?.offset;
    const end = node.position?.end?.offset;
    if (start !== undefined && end !== undefined && end > start) {
      ranges.push({ start: start + offset, end: end + offset });
    }
    return;
  }
  if (!node.children) return;
  for (const child of node.children) {
    collectCodeRanges(child, offset, ranges);
  }
}

/**
 * Mask fenced code blocks, indented code blocks, and inline code spans in a
 * Markdown document using CommonMark + GFM parsing (matching Astro).
 */
export function maskMarkdownCode(markdown: string): MaskedMarkdown {
  const ranges: { start: number; end: number }[] = [];
  const frontmatter = FRONTMATTER.exec(markdown)?.[0] ?? "";
  const bodyOffset = frontmatter.length;
  if (bodyOffset > 0) {
    ranges.push({ start: 0, end: bodyOffset });
  }
  const tree = MARKDOWN_PARSER.parse(markdown.slice(bodyOffset)) as MdastNode;
  collectCodeRanges(tree, bodyOffset, ranges);
  ranges.sort((a, b) => a.start - b.start);

  const pieces: string[] = [];
  let masked = "";
  let cursor = 0;
  for (const { start, end } of ranges) {
    if (start < cursor) continue;
    masked += markdown.slice(cursor, start);
    pieces.push(markdown.slice(start, end));
    masked += `${OPEN}${pieces.length - 1}${CLOSE}`;
    cursor = end;
  }
  masked += markdown.slice(cursor);

  return {
    masked,
    unmask: (text) => text.replace(PLACEHOLDER, (_, index: string) => pieces[Number(index)] ?? ""),
  };
}

/** One inline link destination found in (masked) Markdown text. */
export interface InlineDestination {
  /** Offset of the destination's first character. */
  start: number;
  /** Offset just past the destination. */
  end: number;
  /** The destination as written, angle brackets included. */
  raw: string;
}

const LEADING_LINK_WS = /^[ \t]*(?:\r?\n[ \t]*)?/;
const TITLE_AND_CLOSE =
  /^(?:(?:[ \t]+(?:\r?\n[ \t]*)?|\r?\n[ \t]*)(?:"[^"\n]*"|'[^'\n]*'|\([^)\n]*\)))?[ \t]*(?:\r?\n[ \t]*)?\)/;

/** End of an unbracketed destination: whitespace or an unbalanced `)`. */
function plainDestinationEnd(text: string, start: number): number | undefined {
  let depth = 0;
  let end = start;
  while (end < text.length) {
    const char = text[end] ?? "";
    if (/\s/.test(char)) break;
    if (char === "\\" && end + 1 < text.length) {
      end += 2;
      continue;
    }
    if (char === "(") depth += 1;
    if (char === ")") {
      if (depth === 0) break;
      depth -= 1;
    }
    end += 1;
  }
  return depth === 0 ? end : undefined;
}

/**
 * Find inline link and image destinations, the part after `](`. As in
 * CommonMark, an unbracketed destination may contain balanced parentheses, so
 * `[guide](guide(v2).md)` yields `guide(v2).md`. A `<...>` destination runs
 * to its closing `>`. A candidate counts only when an optional title and `)`
 * follow it.
 */
export function inlineDestinations(text: string): InlineDestination[] {
  const found: InlineDestination[] = [];
  let from = 0;
  for (;;) {
    const marker = text.indexOf("](", from);
    if (marker === -1) break;
    from = marker + 2;
    const ws = LEADING_LINK_WS.exec(text.slice(from))?.[0] ?? "";
    const start = from + ws.length;
    let end: number | undefined;
    if (text[start] === "<") {
      const close = text.indexOf(">", start);
      end = close === -1 || text.slice(start, close).includes("\n") ? undefined : close + 1;
    } else {
      end = plainDestinationEnd(text, start);
    }
    if (end === undefined || end === start) continue;
    if (!TITLE_AND_CLOSE.test(text.slice(end))) continue;
    found.push({ start, end, raw: text.slice(start, end) });
    from = end;
  }
  return found;
}

const COMMONMARK_ESCAPE = /\\([!"#$%&'()*+,\-./:;<=>?@[\\\]^_`{|}~])/g;

/**
 * Decode a raw Markdown link destination for URL/path lookup: strip optional
 * `<...>` delimiters and unescape CommonMark ASCII punctuation escapes.
 */
export function unescapeMarkdownDestination(raw: string): string {
  const bare = raw.startsWith("<") && raw.endsWith(">") ? raw.slice(1, -1) : raw;
  return bare.replace(COMMONMARK_ESCAPE, "$1");
}

function hasBalancedParens(value: string): boolean {
  let depth = 0;
  for (const char of value) {
    if (char === "(") depth += 1;
    else if (char === ")") {
      if (depth === 0) return false;
      depth -= 1;
    }
  }
  return depth === 0;
}

/**
 * Format a resolved destination back into valid Markdown syntax, preserving
 * `<...>` when originally bracketed or when whitespace/unbalanced parens
 * require delimiters or escaping.
 */
export function formatMarkdownDestination(href: string, wasBracketed: boolean): string {
  if (wasBracketed) return `<${href}>`;
  if (/\s/.test(href) && !/[<>]/.test(href)) return `<${href}>`;
  if (!hasBalancedParens(href)) return href.replace(/[()]/g, "\\$&");
  return href;
}

/** Replace every inline link destination with `rewrite(raw)`. */
export function rewriteDestinations(text: string, rewrite: (raw: string) => string): string {
  let out = "";
  let last = 0;
  for (const destination of inlineDestinations(text)) {
    out += text.slice(last, destination.start) + rewrite(destination.raw);
    last = destination.end;
  }
  return out + text.slice(last);
}

/** One `href` or `src` attribute found inside an actual HTML opening/self-closing tag. */
export interface HtmlLinkAttribute {
  /** Offset of the attribute name start. */
  attrStart: number;
  /** Offset just past the closing quote of the attribute value. */
  attrEnd: number;
  /** Offset of the first character inside the quotes. */
  valueStart: number;
  /** Offset just past the last character inside the quotes. */
  valueEnd: number;
  /** Raw attribute value inside the quotes. */
  value: string;
}

const ASCII_ALPHA = /[A-Za-z]/;
const TAG_NAME_CHAR = /[A-Za-z0-9-]/;
const ATTR_NAME_START = /[A-Za-z_:]/;
const ATTR_NAME_CHAR = /[A-Za-z0-9_.:-]/;
const UNQUOTED_ATTR_CHAR = /[^\s"'=<>`]/;

/**
 * Find quoted `href` and `src` attributes that belong to actual HTML opening
 * or self-closing tags, ignoring plain prose (`Set href = "x"`), prefixed
 * attributes (`data-src="..."`), and attribute-like text inside other quoted
 * attribute values.
 */
export function htmlLinkAttributes(text: string): HtmlLinkAttribute[] {
  const found: HtmlLinkAttribute[] = [];
  let cursor = 0;
  while (cursor < text.length) {
    const open = text.indexOf("<", cursor);
    if (open === -1) break;
    if (!ASCII_ALPHA.test(text[open + 1] ?? "")) {
      cursor = open + 1;
      continue;
    }
    let pos = open + 2;
    while (pos < text.length && TAG_NAME_CHAR.test(text[pos] ?? "")) pos += 1;
    const afterTagName = pos;
    if (!/\s/.test(text[pos] ?? "")) {
      cursor = afterTagName;
      continue;
    }
    const tagAttrs: HtmlLinkAttribute[] = [];
    let closed = false;
    while (pos < text.length) {
      let hadSpace = false;
      while (pos < text.length && /\s/.test(text[pos] ?? "")) {
        hadSpace = true;
        pos += 1;
      }
      if (pos >= text.length) break;
      const ch = text[pos] ?? "";
      if (ch === ">") {
        pos += 1;
        closed = true;
        break;
      }
      if (ch === "/") {
        if (text[pos + 1] === ">") {
          pos += 2;
          closed = true;
        }
        break;
      }
      if (!hadSpace || !ATTR_NAME_START.test(ch)) break;
      const attrStart = pos;
      pos += 1;
      while (pos < text.length && ATTR_NAME_CHAR.test(text[pos] ?? "")) pos += 1;
      const name = text.slice(attrStart, pos);
      let eqPos = pos;
      while (eqPos < text.length && /\s/.test(text[eqPos] ?? "")) eqPos += 1;
      if (text[eqPos] !== "=") {
        continue;
      }
      pos = eqPos + 1;
      while (pos < text.length && /\s/.test(text[pos] ?? "")) pos += 1;
      const quote = text[pos];
      if (quote === '"' || quote === "'") {
        const valueStart = pos + 1;
        const close = text.indexOf(quote, valueStart);
        if (close === -1) break;
        const valueEnd = close;
        pos = close + 1;
        const lower = name.toLowerCase();
        if ((lower === "href" || lower === "src") && valueEnd > valueStart) {
          tagAttrs.push({
            attrStart,
            attrEnd: pos,
            valueStart,
            valueEnd,
            value: text.slice(valueStart, valueEnd),
          });
        }
      } else {
        const valStart = pos;
        while (pos < text.length && UNQUOTED_ATTR_CHAR.test(text[pos] ?? "")) pos += 1;
        if (pos === valStart) break;
      }
    }
    if (closed) {
      found.push(...tagAttrs);
      cursor = pos;
    } else {
      cursor = afterTagName;
    }
  }
  return found;
}

/** Replace the value of every HTML `href`/`src` attribute found by `htmlLinkAttributes`. */
export function rewriteHtmlLinkAttributes(
  text: string,
  rewrite: (value: string) => string,
): string {
  const attrs = htmlLinkAttributes(text);
  if (attrs.length === 0) return text;
  let out = "";
  let last = 0;
  for (const attr of attrs) {
    out += text.slice(last, attr.valueStart) + rewrite(attr.value);
    last = attr.valueEnd;
  }
  return out + text.slice(last);
}
