import { readdirSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import {
  artifactHrefs,
  artifactLinkProblems,
  resolveSiteLink,
} from "../../scripts/verify-agent-artifacts";
import { markdownTitle } from "./markdown-text";
import { closesFence, inlineDestinations, maskMarkdownCode, openingFence } from "./markdown-code";
import { rewriteMirrorLinks, siteRepoRoot } from "./markdown-mirror";
import { resolveRepoHref } from "./rehype-repo-links";
import { docIdFromPath, docRoute, isPublishedDoc, markdownRoute, skillRoute } from "./routes";

const repoRoot = fileURLToPath(new URL("../../../../", import.meta.url));
const base = "/ai-skills/";
const options = { base, repoRoot };

function walk(dir: string, prefix = ""): string[] {
  return readdirSync(dir).flatMap((name) => {
    const rel = prefix ? `${prefix}/${name}` : name;
    return statSync(join(dir, name)).isDirectory() ? walk(join(dir, name), rel) : [rel];
  });
}

/** The mirror files a build publishes, derived from the sources like the endpoints. */
function publishedMirrors(): Map<string, string> {
  const mirrors = new Map<string, string>();
  for (const rel of walk(join(repoRoot, "docs")).filter(isPublishedDoc)) {
    mirrors.set(markdownRoute(docRoute(docIdFromPath(rel))), join(repoRoot, "docs", rel));
  }
  for (const id of readdirSync(join(repoRoot, "skills"))) {
    mirrors.set(markdownRoute(skillRoute(id)), join(repoRoot, "skills", id, "SKILL.md"));
  }
  return mirrors;
}

describe("mirror link rewriting", () => {
  const source = join(repoRoot, "docs", "README.md");

  it("points published docs at absolute mirror paths and keeps the rest", () => {
    const markdown = [
      "- [Glossary](glossary.md): terms.",
      "- [ADRs](adr/README.md#accepted) and [probe log](parity/probe-log.md?plain=1#L3).",
      '- <a href="artifacts.md">HTML</a> and ![logo](../npm/ai-skills/README.md)',
      "",
      '[ref]: <smoke-test.md> "Smoke"',
      "",
      "Code `[x](glossary.md)` stays.",
      "",
      "```md",
      "[y](glossary.md)",
      "```",
      "[outside](https://example.com/a.md) and [here](#local)",
    ].join("\n");
    expect(rewriteMirrorLinks(markdown, source, options).split("\n")).toEqual([
      "- [Glossary](/ai-skills/docs/glossary.md): terms.",
      "- [ADRs](/ai-skills/docs/adr.md#accepted) and [probe log](https://github.com/lgtm-hq/ai-skills/blob/main/docs/parity/probe-log.md?plain=1#L3).",
      '- <a href="/ai-skills/docs/artifacts.md">HTML</a> and ![logo](https://github.com/lgtm-hq/ai-skills/blob/main/npm/ai-skills/README.md)',
      "",
      '[ref]: </ai-skills/docs/smoke-test.md> "Smoke"',
      "",
      "Code `[x](glossary.md)` stays.",
      "",
      "```md",
      "[y](glossary.md)",
      "```",
      "[outside](https://example.com/a.md) and [here](#local)",
    ]);
  });

  it("keeps query strings when rewriting HTML links too", () => {
    expect(resolveRepoHref("parity/probe-log.md?raw=1#L1", source, options)).toBe(
      "https://github.com/lgtm-hq/ai-skills/blob/main/docs/parity/probe-log.md?raw=1#L1",
    );
    expect(resolveRepoHref("glossary.md?x=1#t", source, options)).toBe(
      "/ai-skills/docs/glossary/?x=1#t",
    );
  });

  it("finds the repository root from apps/site", () => {
    expect(siteRepoRoot(join(repoRoot, "apps", "site"))).toBe(repoRoot.replace(/\/$/, ""));
    expect(() => siteRepoRoot("/")).toThrow(/repository root/);
  });
});

describe("following links from the real mirror URLs", () => {
  const mirrors = publishedMirrors();
  const files = new Set([...mirrors.keys(), "index.html", "llms.txt", "catalog.json"]);
  const indexes = ["docs.md", "docs/adr.md", "docs/parity.md"];

  it.each(indexes)("every same-site link in /ai-skills/%s resolves", (mirror) => {
    const sourceFile = mirrors.get(mirror);
    expect(sourceFile, `${mirror} is published`).toBeDefined();
    const text = rewriteMirrorLinks(
      readFileSync(sourceFile ?? "", "utf8"),
      sourceFile ?? "",
      options,
    );
    const sameSite = artifactHrefs(text).filter((href) => href.startsWith(base));
    expect(sameSite.length).toBeGreaterThan(0);
    for (const href of sameSite) {
      const result = resolveSiteLink(href, mirror, files, base);
      expect(result, `${mirror} -> ${href}`).toMatchObject({ kind: "file" });
    }
  });

  it("every mirror resolves all of its same-site links", () => {
    const broken: string[] = [];
    for (const [mirror, sourceFile] of mirrors) {
      const text = rewriteMirrorLinks(readFileSync(sourceFile, "utf8"), sourceFile, options);
      for (const href of artifactHrefs(text)) {
        const result = resolveSiteLink(href, mirror, files, base);
        if (result.kind === "problem") broken.push(`${mirror}: ${result.problem}`);
      }
    }
    expect(broken).toEqual([]);
  });
});

describe("code spans and the repository root", () => {
  const source = join(repoRoot, "docs", "README.md");

  const spansOf = (text: string): string[] => {
    const { masked, unmask } = maskMarkdownCode(text);
    return [...masked.matchAll(/\uE000\d+\uE001/g)].map((match) => unmask(match[0]));
  };

  it("ends a code span only at a run of the same width", () => {
    expect(spansOf("a ``[x](glossary.md) `literal` `` b")).toEqual([
      "``[x](glossary.md) `literal` ``",
    ]);
    expect(spansOf("`one` and ``two``")).toEqual(["`one`", "``two``"]);
    expect(spansOf("unmatched `` and `x`")).toEqual(["`x`"]);
  });

  it("keeps spans across line breaks in a paragraph, but not across a blank line", () => {
    expect(spansOf("start `example\n[x](glossary.md)\n` end")).toEqual([
      "`example\n[x](glossary.md)\n`",
    ]);
    expect(spansOf("open `here\n\nclosed` later")).toEqual([]);
    expect(spansOf("```md\n[y](glossary.md)\n```")).toEqual(["```md\n[y](glossary.md)\n```"]);
    const { masked, unmask } = maskMarkdownCode("a `b` c\n\n```\nd\n```\n");
    expect(unmask(masked)).toBe("a `b` c\n\n```\nd\n```\n");
  });

  it("rewrites the same link outside code and leaves it inside code", () => {
    const single = "Example: `[x](glossary.md)` and [x](glossary.md).";
    expect(rewriteMirrorLinks(single, source, options)).toBe(
      "Example: `[x](glossary.md)` and [x](/ai-skills/docs/glossary.md).",
    );
    const multi = "Example: `see\n[x](glossary.md)\nhere` and\n[x](glossary.md).";
    expect(rewriteMirrorLinks(multi, source, options)).toBe(
      "Example: `see\n[x](glossary.md)\nhere` and\n[x](/ai-skills/docs/glossary.md).",
    );
    const nested = "See ``[x](glossary.md) `literal` `` and [y](glossary.md).";
    expect(rewriteMirrorLinks(nested, source, options)).toBe(
      "See ``[x](glossary.md) `literal` `` and [y](/ai-skills/docs/glossary.md).",
    );
    expect(rewriteMirrorLinks("[ref]: glossary.md\n`[ref]: glossary.md`", source, options)).toBe(
      "[ref]: /ai-skills/docs/glossary.md\n`[ref]: glossary.md`",
    );
  });

  it("sends links to the repository root to the repository", () => {
    expect(resolveRepoHref("../", source, options)).toBe("https://github.com/lgtm-hq/ai-skills");
    expect(resolveRepoHref("../#readme", source, options)).toBe(
      "https://github.com/lgtm-hq/ai-skills#readme",
    );
  });
});

describe("fences and link destinations", () => {
  const source = join(repoRoot, "docs", "README.md");
  const tildeExample = ["~~~md", "~~~text", "[x](glossary.md)", "~~~", "[x](glossary.md)"].join(
    "\n",
  );

  it("closes a fence only with whitespace after it", () => {
    expect(openingFence("~~~md")).toBe("~~~");
    expect(closesFence("~~~text", "~~~")).toBe(false);
    expect(closesFence("~~~  ", "~~~")).toBe(true);
    expect(closesFence("````", "```")).toBe(true);
    expect(closesFence("```", "~~~")).toBe(false);
  });

  it("does not treat a backtick info string with a backtick as a fence", () => {
    expect(openingFence("```js")).toBe("```");
    expect(openingFence("```x``` and [y](glossary.md)")).toBeUndefined();
    expect(openingFence("~~~ `ok` for tildes")).toBe("~~~");
  });

  it("rewrites the real link after a tilde block whose content looks like a fence", () => {
    expect(rewriteMirrorLinks(tildeExample, source, options).split("\n")).toEqual([
      "~~~md",
      "~~~text",
      "[x](glossary.md)",
      "~~~",
      "[x](/ai-skills/docs/glossary.md)",
    ]);
    expect(artifactHrefs(tildeExample)).toEqual(["glossary.md"]);
  });

  it("keeps links after a line that starts with a triple-backtick inline span", () => {
    const text = "```code``` then [y](glossary.md)\n\n[z](glossary.md)";
    expect(rewriteMirrorLinks(text, source, options)).toBe(
      "```code``` then [y](/ai-skills/docs/glossary.md)\n\n[z](/ai-skills/docs/glossary.md)",
    );
    expect(artifactHrefs(text)).toEqual(["glossary.md"]);
  });

  it("keeps balanced parentheses in link destinations", () => {
    expect(inlineDestinations('[g](guide(v2).md) and [h](<a b.md> "T")').map((d) => d.raw)).toEqual(
      ["guide(v2).md", "<a b.md>"],
    );
    expect(inlineDestinations("[g](open(.md")).toEqual([]);
    expect(
      rewriteMirrorLinks(
        '[g](parity/probe-log(v2).md#x) and [t](glossary.md "T")',
        source,
        options,
      ),
    ).toBe(
      '[g](/ai-skills/docs/parity/probe-log(v2).md#x) and [t](/ai-skills/docs/glossary.md "T")',
    );
    expect(artifactHrefs("[g](/ai-skills/docs/guide(v2).md)")).toEqual([
      "/ai-skills/docs/guide(v2).md",
    ]);
  });

  it("handles escaped parentheses and absolute parenthesized URLs in mirrors and artifactLinkProblems", () => {
    const absUrl = "https://lgtm-hq.github.io/ai-skills/docs/guide(v2).md";
    expect(artifactHrefs(`[absolute](${absUrl})`)).toEqual([absUrl]);
    expect(
      artifactHrefs(
        `[absolute](${absUrl}) and https://lgtm-hq.github.io/ai-skills/docs/glossary.md.`,
      ),
    ).toEqual([absUrl, "https://lgtm-hq.github.io/ai-skills/docs/glossary.md"]);
    expect(artifactHrefs("[escaped](/ai-skills/docs/guide\\(v2\\).md)")).toEqual([
      "/ai-skills/docs/guide(v2).md",
    ]);
    expect(rewriteMirrorLinks("[escaped](guide\\(v2\\).md)", source, options)).toBe(
      "[escaped](/ai-skills/docs/guide(v2).md)",
    );
    expect(rewriteMirrorLinks("[unbalanced](guide\\)v2.md)", source, options)).toBe(
      "[unbalanced](/ai-skills/docs/guide\\)v2.md)",
    );
    const artifacts = new Map<string, string>([
      [
        "docs.md",
        [
          "[relative](/ai-skills/docs/guide(v2).md)",
          "[escaped](/ai-skills/docs/guide\\(v2\\).md)",
          `[absolute](${absUrl})`,
          "Bare: https://lgtm-hq.github.io/ai-skills/docs/glossary.md",
        ].join("\n"),
      ],
    ]);
    const files = ["docs.md", "docs/guide(v2).md", "docs/glossary.md"];
    expect(artifactLinkProblems(artifacts, [], files, "/ai-skills/")).toEqual([]);
    const brokenBare = new Map<string, string>([
      ["docs.md", "Bare: https://lgtm-hq.github.io/ai-skills/docs/missing.md"],
    ]);
    expect(artifactLinkProblems(brokenBare, [], files, "/ai-skills/")).toEqual([
      "docs.md: https://lgtm-hq.github.io/ai-skills/docs/missing.md does not resolve to a built file",
    ]);
  });

  it("rewrites quoted HTML attributes without Markdown escaping, supports single quotes, masks indented code, and keeps C# titles", () => {
    expect(rewriteMirrorLinks('<a href="guide)v2.md">Guide</a>', source, options)).toBe(
      '<a href="/ai-skills/docs/guide)v2.md">Guide</a>',
    );
    expect(rewriteMirrorLinks("<a href='glossary.md'>Glossary</a>", source, options)).toBe(
      "<a href='/ai-skills/docs/glossary.md'>Glossary</a>",
    );
    expect(artifactHrefs('<a href="/ai-skills/docs/guide)v2.md">G</a>')).toEqual([
      "/ai-skills/docs/guide)v2.md",
    ]);
    expect(artifactHrefs("<a href='/ai-skills/docs/glossary.md'>G</a>")).toEqual([
      "/ai-skills/docs/glossary.md",
    ]);
    const htmlArtifacts = new Map<string, string>([
      ["docs.md", '<a href="/ai-skills/docs/guide)v2.md">Guide</a>'],
    ]);
    expect(
      artifactLinkProblems(htmlArtifacts, [], ["docs.md", "docs/guide)v2.md"], "/ai-skills/"),
    ).toEqual([]);
    const indented = "Intro\n\n    [example](glossary.md)\n\n[real](glossary.md)";
    expect(rewriteMirrorLinks(indented, source, options)).toBe(
      "Intro\n\n    [example](glossary.md)\n\n[real](/ai-skills/docs/glossary.md)",
    );
    expect(artifactHrefs(indented)).toEqual(["glossary.md"]);
    expect(markdownTitle("# C#", "fallback")).toBe("C#");
    expect(markdownTitle("# Topic#", "fallback")).toBe("Topic#");
    expect(markdownTitle("# Topic ###", "fallback")).toBe("Topic");
  });

  it("keeps nested list links live, allows opposite quotes and whitespace in HTML attrs, and masks quoted fences", () => {
    const nestedList =
      "- Parent\n\n    - [Nested gloss](glossary.md)\n\nParagraph\n\n    [code4](glossary.md)\n\n\t[codetab](glossary.md)";
    expect(rewriteMirrorLinks(nestedList, source, options)).toBe(
      "- Parent\n\n    - [Nested gloss](/ai-skills/docs/glossary.md)\n\nParagraph\n\n    [code4](glossary.md)\n\n\t[codetab](glossary.md)",
    );
    expect(artifactHrefs(nestedList)).toEqual(["glossary.md"]);

    const apostrophe = '<a href="glossary.md?q=O\'Brien">Glossary</a>';
    expect(rewriteMirrorLinks(apostrophe, source, options)).toBe(
      '<a href="/ai-skills/docs/glossary.md?q=O\'Brien">Glossary</a>',
    );
    expect(artifactHrefs('<a href="/ai-skills/docs/glossary.md?q=O\'Brien">G</a>')).toEqual([
      "/ai-skills/docs/glossary.md?q=O'Brien",
    ]);

    const spaced = '<a href = "glossary.md">Glossary</a>';
    expect(rewriteMirrorLinks(spaced, source, options)).toBe(
      '<a href = "/ai-skills/docs/glossary.md">Glossary</a>',
    );
    expect(artifactHrefs(spaced)).toEqual(["glossary.md"]);

    const quotedFence = "> ~~~md\n> [example](missing.md)\n> ~~~\n\n[real](glossary.md)";
    expect(rewriteMirrorLinks(quotedFence, source, options)).toBe(
      "> ~~~md\n> [example](missing.md)\n> ~~~\n\n[real](/ai-skills/docs/glossary.md)",
    );
    expect(artifactHrefs(quotedFence)).toEqual(["glossary.md"]);
  });

  it("masks indented code and fences inside lists, excludes thematic breaks, and ignores prose/prefixed attributes", () => {
    const listAndThematic = [
      "- Parent",
      "",
      "      [example](glossary.md)",
      "",
      "- - -",
      "",
      "    [top-level](glossary.md)",
    ].join("\n");
    expect(rewriteMirrorLinks(listAndThematic, source, options)).toBe(listAndThematic);
    expect(artifactHrefs(listAndThematic)).toEqual([]);

    const listFence = [
      "- Parent",
      "",
      "    ~~~md",
      "    [example](glossary.md)",
      "",
      "    [second](glossary.md)",
      "    ~~~",
    ].join("\n");
    expect(rewriteMirrorLinks(listFence, source, options)).toBe(listFence);
    expect(artifactHrefs(listFence)).toEqual([]);

    const proseAndPrefixed = [
      'Set href = "glossary.md" for this example.',
      "Or href=\"glossary.md\" and src='artifacts.md'.",
      '<img data-src="glossary.md" data-href="artifacts.md" alt="x">',
      '<a title=\'href="glossary.md"\' download href="artifacts.md">A</a>',
    ].join("\n");
    expect(rewriteMirrorLinks(proseAndPrefixed, source, options)).toBe(
      [
        'Set href = "glossary.md" for this example.',
        "Or href=\"glossary.md\" and src='artifacts.md'.",
        '<img data-src="glossary.md" data-href="artifacts.md" alt="x">',
        '<a title=\'href="glossary.md"\' download href="/ai-skills/docs/artifacts.md">A</a>',
      ].join("\n"),
    );
    expect(artifactHrefs(proseAndPrefixed)).toEqual(["artifacts.md"]);
  });

  it("handles ordered list siblings, lazy blockquote continuations, and escaped backticks like Astro", () => {
    const orderedSiblings = ["9. First", "10. Second", "", "       [live](glossary.md)"].join("\n");
    expect(rewriteMirrorLinks(orderedSiblings, source, options)).toBe(
      ["9. First", "10. Second", "", "       [live](/ai-skills/docs/glossary.md)"].join("\n"),
    );
    expect(artifactHrefs(orderedSiblings)).toEqual(["glossary.md"]);

    const lazyCode = ["> example `a", "[inside](glossary.md)`"].join("\n");
    expect(rewriteMirrorLinks(lazyCode, source, options)).toBe(lazyCode);
    expect(artifactHrefs(lazyCode)).toEqual([]);

    const lazyLink = ["> Quote", "    [continued](glossary.md)"].join("\n");
    expect(rewriteMirrorLinks(lazyLink, source, options)).toBe(
      ["> Quote", "    [continued](/ai-skills/docs/glossary.md)"].join("\n"),
    );
    expect(artifactHrefs(lazyLink)).toEqual(["glossary.md"]);

    const escapedBacktick = "\\` [guide](glossary.md) `";
    expect(rewriteMirrorLinks(escapedBacktick, source, options)).toBe(
      "\\` [guide](/ai-skills/docs/glossary.md) `",
    );
    expect(artifactHrefs(escapedBacktick)).toEqual(["glossary.md"]);
  });

  it("preserves first-line definitions after frontmatter, handles empty frontmatter, and recognizes multiline destinations", () => {
    for (const eol of ["\n", "\r\n"]) {
      const firstLineRef = [
        "---",
        "title: Documentation",
        "---",
        "[ref]: glossary.md",
        "",
        "# Documentation",
        "",
        "See [first reference][ref].",
      ].join(eol);
      expect(rewriteMirrorLinks(firstLineRef, source, options)).toBe(
        [
          "---",
          "title: Documentation",
          "---",
          "[ref]: /ai-skills/docs/glossary.md",
          "",
          "# Documentation",
          "",
          "See [first reference][ref].",
        ].join(eol),
      );
      expect(artifactHrefs(firstLineRef)).toEqual(["glossary.md"]);
    }

    const emptyFrontmatter = [
      "---",
      "---",
      "[empty-frontmatter](glossary.md)",
      "",
      "---",
      "",
      "# Documentation",
    ].join("\n");
    expect(rewriteMirrorLinks(emptyFrontmatter, source, options)).toBe(
      [
        "---",
        "---",
        "[empty-frontmatter](/ai-skills/docs/glossary.md)",
        "",
        "---",
        "",
        "# Documentation",
      ].join("\n"),
    );
    expect(artifactHrefs(emptyFrontmatter)).toEqual(["glossary.md"]);

    const multilineDest = "[guide](\n./glossary.md\n)";
    expect(rewriteMirrorLinks(multilineDest, source, options)).toBe(
      "[guide](\n/ai-skills/docs/glossary.md\n)",
    );
    expect(artifactHrefs(multilineDest)).toEqual(["./glossary.md"]);
    expect(inlineDestinations("[broken](\n\n./glossary.md\n)")).toEqual([]);
  });
});
