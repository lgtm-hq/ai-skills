/**
 * Mask Markdown code so link handling never sees literal examples.
 *
 * Shared by the mirror link rewriter and the artifact gate. Fenced code blocks
 * and inline code spans are replaced with placeholders; `unmask` puts the
 * original text back. Inline spans follow CommonMark: a span opened by a run
 * of N backticks ends at the next run of exactly N backticks in the same
 * paragraph, so a span may cross line breaks but not a blank line, and a run
 * with no closing partner is literal text.
 */

const OPEN = "";
const CLOSE = "";
const FENCE = /^ {0,3}(`{3,}|~{3,})/;
const PLACEHOLDER = /(\d+)/g;

export interface MaskedMarkdown {
  /** The text with code replaced by placeholders. */
  masked: string;
  /** Restore the code in a (possibly rewritten) masked text. */
  unmask: (text: string) => string;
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
  const flush = (): void => {
    if (paragraph.length > 0) out.push(maskInline(paragraph.join("\n"), store));
    paragraph = [];
  };
  for (let index = 0; index < lines.length; index += 1) {
    const line = lines[index] ?? "";
    const fence = FENCE.exec(line)?.[1];
    if (fence) {
      flush();
      const block = [line];
      let end = index + 1;
      for (; end < lines.length; end += 1) {
        const candidate = lines[end] ?? "";
        block.push(candidate);
        const closing = FENCE.exec(candidate)?.[1];
        if (closing && closing[0] === fence[0] && closing.length >= fence.length) break;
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
    paragraph.push(line);
  }
  flush();
  return {
    masked: out.join("\n"),
    unmask: (text) => text.replace(PLACEHOLDER, (_, index: string) => pieces[Number(index)] ?? ""),
  };
}
