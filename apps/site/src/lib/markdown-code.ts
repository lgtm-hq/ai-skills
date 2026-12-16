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

const THEMATIC_BREAK = /^ {0,3}(?:(?:-[ \t]*){3,}|(?:_[ \t]*){3,}|(?:\*[ \t]*){3,})$/;
const ATX_HEADING = /^ {0,3}#{1,6}(?:[ \t]|$)/;
const LIST_MARKER = /^( {0,3})([-*+]|(\d{1,9})[.)])([ \t]*)(.*)$/;

/** Strip up to `maxDepth` leading CommonMark blockquote markers (`>` with optional single space). */
function stripBlockquotes(
  line: string,
  maxDepth = Number.POSITIVE_INFINITY,
): { depth: number; rest: string } {
  let depth = 0;
  let rest = line;
  while (depth < maxDepth) {
    const match = /^ {0,3}> ?/.exec(rest);
    if (!match) break;
    depth += 1;
    rest = rest.slice(match[0].length);
  }
  return { depth, rest };
}

/** Measure leading indentation in CommonMark columns (tab stops every 4). */
function leadingColumns(line: string, startCol = 0): number {
  let col = startCol;
  for (const char of line) {
    if (char === " ") col += 1;
    else if (char === "\t") col += 4 - (col % 4);
    else break;
  }
  return col - startCol;
}

/** Strip up to `target` columns of leading whitespace, expanding any split tab into spaces. */
function stripColumns(line: string, target: number): string {
  let col = 0;
  let index = 0;
  while (index < line.length && col < target) {
    const char = line[index];
    if (char === " ") {
      col += 1;
      index += 1;
    } else if (char === "\t") {
      const next = col + (4 - (col % 4));
      index += 1;
      if (next > target) return " ".repeat(next - target) + line.slice(index);
      col = next;
    } else {
      break;
    }
  }
  return line.slice(index);
}

/** Parse a CommonMark list marker at the start of `rest` (already stripped to `baseCol`). */
function parseListMarker(
  rest: string,
  baseCol: number,
  inParagraph: boolean,
): { contentCol: number; isIndentedCode: boolean; rest: string } | undefined {
  if (THEMATIC_BREAK.test(rest)) return undefined;
  const match = LIST_MARKER.exec(rest);
  if (!match) return undefined;
  const spacesBefore = match[1] ?? "";
  const marker = match[2] ?? "";
  const digits = match[3];
  const afterWs = match[4] ?? "";
  const content = match[5] ?? "";
  if (afterWs.length === 0 && content.length > 0) return undefined;
  if (inParagraph && (content.trim() === "" || (digits !== undefined && digits !== "1"))) {
    return undefined;
  }
  const markerEndCol = baseCol + spacesBefore.length + marker.length;
  const wsCols = leadingColumns(afterWs, markerEndCol);
  if (content.trim() === "" || wsCols === 0) {
    return { contentCol: markerEndCol + 1, isIndentedCode: false, rest: "" };
  }
  if (wsCols > 4) {
    return { contentCol: markerEndCol + 1, isIndentedCode: true, rest: content };
  }
  return { contentCol: markerEndCol + wsCols, isIndentedCode: false, rest: content };
}

/** Mask fenced code blocks, indented code blocks, and inline code spans in a Markdown document. */
export function maskMarkdownCode(markdown: string): MaskedMarkdown {
  const pieces: string[] = [];
  const store = (code: string): string => {
    pieces.push(code);
    return `${OPEN}${pieces.length - 1}${CLOSE}`;
  };
  const lines = markdown.split("\n");
  const out: string[] = [];
  let paragraph: string[] = [];
  let listCols: number[] = [];
  let quoteDepth = 0;
  const flush = (): void => {
    if (paragraph.length > 0) out.push(maskInline(paragraph.join("\n"), store));
    paragraph = [];
  };
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index] ?? "";
    const { depth, rest: afterQuote } = stripBlockquotes(line);
    if (depth !== quoteDepth) {
      flush();
      listCols = [];
      quoteDepth = depth;
    }
    if (afterQuote.trim() === "") {
      flush();
      out.push(line);
      continue;
    }
    const indent = leadingColumns(afterQuote);
    const poppedCols = [...listCols];
    while (poppedCols.length > 0 && indent < (poppedCols[poppedCols.length - 1] ?? 0)) {
      poppedCols.pop();
    }
    const poppedBase = poppedCols[poppedCols.length - 1] ?? 0;
    const poppedInner = stripColumns(afterQuote, poppedBase);
    const poppedThematic = THEMATIC_BREAK.test(poppedInner);
    const poppedHeading = ATX_HEADING.test(poppedInner);
    const poppedFence = openingFence(poppedInner);
    const poppedList = parseListMarker(poppedInner, poppedBase, paragraph.length > 0);
    if (
      paragraph.length === 0 ||
      poppedThematic ||
      poppedHeading ||
      poppedFence !== undefined ||
      poppedList !== undefined
    ) {
      listCols = poppedCols;
    }
    const containerCol = listCols[listCols.length - 1] ?? 0;
    const inner = stripColumns(afterQuote, containerCol);

    if (poppedThematic && listCols === poppedCols) {
      flush();
      out.push(line);
      continue;
    }
    if (poppedHeading && listCols === poppedCols) {
      flush();
      out.push(maskInline(line, store));
      continue;
    }
    if (poppedList && listCols === poppedCols) {
      flush();
      listCols = [...listCols, poppedList.contentCol];
      if (poppedList.isIndentedCode) {
        out.push(store(line));
        continue;
      }
      let nextCol = poppedList.contentCol;
      let restAfterMarker = poppedList.rest;
      let maskedMarkerLine = false;
      for (;;) {
        const nested = parseListMarker(restAfterMarker, nextCol, false);
        if (!nested) break;
        listCols.push(nested.contentCol);
        nextCol = nested.contentCol;
        if (nested.isIndentedCode) {
          out.push(store(line));
          maskedMarkerLine = true;
          break;
        }
        restAfterMarker = nested.rest;
      }
      if (maskedMarkerLine) {
        continue;
      }
      if (THEMATIC_BREAK.test(restAfterMarker)) {
        out.push(line);
        continue;
      }
      if (ATX_HEADING.test(restAfterMarker)) {
        out.push(maskInline(line, store));
        continue;
      }
      const listFence = openingFence(restAfterMarker);
      if (listFence) {
        const block = [line];
        let end = index + 1;
        for (; end < lines.length; end += 1) {
          const candidate = lines[end] ?? "";
          const candQuote = stripBlockquotes(candidate, depth);
          if (candQuote.depth < depth) {
            end -= 1;
            break;
          }
          if (candQuote.rest.trim() === "") {
            block.push(candidate);
            continue;
          }
          if (leadingColumns(candQuote.rest) < nextCol) {
            end -= 1;
            break;
          }
          block.push(candidate);
          if (closesFence(stripColumns(candQuote.rest, nextCol), listFence)) break;
        }
        out.push(store(block.join("\n")));
        index = end;
        continue;
      }
      if (restAfterMarker.trim() === "") {
        out.push(line);
      } else {
        paragraph.push(line);
      }
      continue;
    }
    const fence = openingFence(inner);
    if (fence) {
      flush();
      const block = [line];
      let end = index + 1;
      for (; end < lines.length; end += 1) {
        const candidate = lines[end] ?? "";
        const candQuote = stripBlockquotes(candidate, depth);
        if (candQuote.depth < depth) {
          end -= 1;
          break;
        }
        if (candQuote.rest.trim() === "") {
          block.push(candidate);
          continue;
        }
        if (containerCol > 0 && leadingColumns(candQuote.rest) < containerCol) {
          end -= 1;
          break;
        }
        block.push(candidate);
        if (closesFence(stripColumns(candQuote.rest, containerCol), fence)) break;
      }
      out.push(store(block.join("\n")));
      index = end;
      continue;
    }
    if (paragraph.length === 0 && indent >= containerCol + 4) {
      const block = [line];
      let end = index;
      while (end + 1 < lines.length) {
        const next = lines[end + 1] ?? "";
        const nextQuote = stripBlockquotes(next, depth);
        if (nextQuote.depth < depth) break;
        if (nextQuote.rest.trim() === "" || leadingColumns(nextQuote.rest) >= containerCol + 4) {
          block.push(next);
          end += 1;
        } else {
          break;
        }
      }
      while (
        block.length > 1 &&
        stripBlockquotes(block[block.length - 1] ?? "", depth).rest.trim() === ""
      ) {
        block.pop();
        end -= 1;
      }
      out.push(store(block.join("\n")));
      index = end;
      continue;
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
