/**
 * Markdown structure shared by the mirror link rewriter and the artifact gate,
 * so both see the same links and the same literal code.
 *
 * Fenced code blocks and inline code spans are replaced with placeholders;
 * `unmask` puts the original text back. Fences follow CommonMark: a closing
 * fence uses the opening character, is at least as long and has only
 * whitespace after it, and a backtick fence's info string may not contain a
 * backtick. Inline spans follow CommonMark too: a span opened by a run of N
 * backticks ends at the next run of exactly N backticks in the same paragraph,
 * so a span may cross line breaks but not a blank line, and a run with no
 * closing partner is literal text.
 */

const OPEN = "";
const CLOSE = "";
const PLACEHOLDER = /(\d+)/g;
const FENCE_OPEN = /^ {0,3}(`{3,}|~{3,})(.*)$/;
const FENCE_CLOSE = /^ {0,3}(`{3,}|~{3,})[ \t]*$/;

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

/** Mask inline code spans in one paragraph (no blank lines inside). */
function maskInline(paragraph: string, store: (code: string) => string): string {
  let out = "";
  let index = 0;
  while (index < paragraph.length) {
    const open = paragraph.indexOf("`", index);
    if (open === -1) {
      out += paragraph.slice(index);
      break;
    }
    let openEnd = open;
    while (paragraph[openEnd] === "`") openEnd += 1;
    const width = openEnd - open;
    let close = -1;
    let search = openEnd;
    while (search < paragraph.length) {
      const start = paragraph.indexOf("`", search);
      if (start === -1) break;
      let end = start;
      while (paragraph[end] === "`") end += 1;
      if (end - start === width) {
        close = end;
        break;
      }
      search = end;
    }
    if (close === -1) {
      out += paragraph.slice(index, openEnd);
      index = openEnd;
      continue;
    }
    out += paragraph.slice(index, open) + store(paragraph.slice(open, close));
    index = close;
  }
  return out;
}

const BLOCKQUOTE_PREFIX = /^(?: {0,3}> ?)+/;
const LIST_ITEM_START = /^ {0,3}(?:[-*+]|\d{1,9}[.)])(?:[ \t]+|$)/;

/** Mask fenced code blocks and inline code spans in a Markdown document. */
export function maskMarkdownCode(markdown: string): MaskedMarkdown {
  const pieces: string[] = [];
  const store = (code: string): string => {
    pieces.push(code);
    return `${OPEN}${pieces.length - 1}${CLOSE}`;
  };
  const lines = markdown.split("\n");
  const out: string[] = [];
  let paragraph: string[] = [];
  let inList = false;
  const flush = (): void => {
    if (paragraph.length > 0) out.push(maskInline(paragraph.join("\n"), store));
    paragraph = [];
  };
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index] ?? "";
    const quoteMatch = BLOCKQUOTE_PREFIX.exec(line);
    const quotePrefix = quoteMatch?.[0] ?? "";
    const innerLine = quotePrefix ? line.slice(quotePrefix.length) : line;
    const fence = openingFence(innerLine);
    if (fence) {
      flush();
      const block = [line];
      let end = index + 1;
      for (; end < lines.length; end += 1) {
        const candidate = lines[end] ?? "";
        if (quotePrefix) {
          const candQuote = BLOCKQUOTE_PREFIX.exec(candidate)?.[0] ?? "";
          if (!candQuote) {
            end -= 1;
            break;
          }
          block.push(candidate);
          if (closesFence(candidate.slice(candQuote.length), fence)) break;
        } else {
          block.push(candidate);
          if (closesFence(candidate, fence)) break;
        }
      }
      out.push(store(block.join("\n")));
      index = end;
      if (!quotePrefix) inList = false;
      continue;
    }
    if (paragraph.length === 0 && !inList && /^(?: {4}|\t)/.test(line) && line.trim() !== "") {
      const block = [line];
      let end = index;
      while (end + 1 < lines.length) {
        const next = lines[end + 1] ?? "";
        if (next.trim() === "" || /^(?: {4}|\t)/.test(next)) {
          block.push(next);
          end += 1;
        } else {
          break;
        }
      }
      while (block.length > 1 && (block[block.length - 1] ?? "").trim() === "") {
        block.pop();
        end -= 1;
      }
      out.push(store(block.join("\n")));
      index = end;
      continue;
    }
    if (line.trim() === "") {
      flush();
      out.push(line);
      continue;
    }
    if (LIST_ITEM_START.test(line)) {
      inList = true;
    } else if (!/^(?: {4}|\t)/.test(line)) {
      inList = false;
    }
    paragraph.push(line);
  }
  flush();
  return {
    masked: out.join("\n"),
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

const TITLE_AND_CLOSE = /^(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^)\n]*\)))?[ \t]*\)/;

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
    let start = from;
    while (text[start] === " " || text[start] === "\t") start += 1;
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
