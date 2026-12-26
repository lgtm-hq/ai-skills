/** Plain-text helpers for page titles and meta descriptions from Markdown. */

/** Strip inline Markdown and HTML so text can go in a title or meta tag. */
export function stripInlineMarkdown(text: string): string {
  return (
    text
      // `-{2}`: Semgrep reads a literal `<!--` here as an HTML comment and skips code.
      .replace(/<!-{2}[\s\S]*?-->/g, "")
      .replace(/<[^>]+>/g, "")
      .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
      .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
      .replace(/\[([^\]]+)\]\[[^\]]*\]/g, "$1")
      .replace(/`([^`]*)`/g, "$1")
      .replace(/(\*\*|__)(.+?)\1/g, "$2")
      .replace(/(^|[^\w*])[*_]([^*_\n]+)[*_](?=$|[^\w*])/g, "$1$2")
      .replace(/\s+/g, " ")
      .trim()
  );
}

/** First level-one ATX heading of a Markdown body, as plain text. */
export function markdownTitle(body: string, fallback: string): string {
  const heading = /^#[ \t]+(.+?)(?:[ \t]+#+)?[ \t]*$/m.exec(body)?.[1];
  return heading ? stripInlineMarkdown(heading) : fallback;
}

const NON_PROSE = /^(#|\||```|~~~|<|>|-{3,}|\*{3,}|[-*+] |\d+[.)] )/;

/**
 * First prose paragraph after the title, shortened to `limit` characters at a
 * word boundary. Headings, tables, lists, fences, quotes and HTML are skipped.
 */
export function markdownSummary(body: string, limit = 158): string {
  const withoutFences = body.replace(/^(```|~~~)[\s\S]*?^\1[^\n]*$/gm, "");
  const paragraphs = withoutFences
    // `-{2}`: Semgrep reads a literal `<!--` here as an HTML comment and skips code.
    .replace(/<!-{2}[\s\S]*?-->/g, "")
    .split(/\n\s*\n/)
    .map((block) => block.trim())
    .filter((block) => block && !NON_PROSE.test(block));
  const text = stripInlineMarkdown(paragraphs[0] ?? "");
  if (text.length <= limit) return text;
  const cut = text.slice(0, limit - 1);
  const space = cut.lastIndexOf(" ");
  return `${(space > limit / 2 ? cut.slice(0, space) : cut).replace(/[\s,;:.]+$/, "")}…`;
}
