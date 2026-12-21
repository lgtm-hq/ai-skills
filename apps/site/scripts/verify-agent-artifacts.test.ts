import { describe, expect, it } from "vitest";
import { fileURLToPath } from "node:url";
import { catalogJsonSchema } from "../src/lib/catalog-json";
import type { Provenance } from "../src/lib/provenance";
import {
  artifactHrefs,
  artifactLinkProblems,
  decodeEntities,
  expectedMirror,
  expectedMirrorText,
  htmlTitle,
  internalLinkProblems,
  markdownParityProblems,
  mirrorPage,
  mirrorSource,
  mirrorTitle,
  provenanceProblems,
  publishedSchemaProblems,
  readStamp,
  resolveSiteLink,
  sourceCounts,
} from "./verify-agent-artifacts";

const repoRoot = fileURLToPath(new URL("../../../", import.meta.url));
const SHA = "a".repeat(40);
const build: Provenance = {
  schema_version: 1,
  version: "0.34.0",
  commit_sha: SHA,
  channel: "main-unreleased",
};

describe("source counts", () => {
  it("counts the repository catalogs directly", () => {
    const counts = sourceCounts(repoRoot);
    expect(counts.bundles).toBeGreaterThan(0);
    expect(counts.skills).toBeGreaterThan(counts.ungrouped);
    expect(counts.vendors).toBeGreaterThan(0);
  });
});

describe("provenance check", () => {
  const stamp = (sha: string, version = "0.34.0") =>
    readStamp(
      `schema_version: 1\nversion: ${version}\ncommit_sha: ${sha}\nchannel: main-unreleased\n`,
    );

  it("accepts the stamp of this build", () => {
    expect(provenanceProblems(stamp(SHA), build)).toEqual([]);
  });

  it("rejects a stale commit or version from an older build", () => {
    const stale = "4563e81551ebc4686f1a40d2a4eaf67b01bbf3cb";
    expect(provenanceProblems(stamp(stale, "0.33.0"), build)).toEqual([
      "version is 0.33.0; this build is 0.34.0",
      `commit_sha is ${stale}; this build is ${SHA}`,
    ]);
  });

  it("names each missing or malformed field", () => {
    expect(provenanceProblems(readStamp("version: 1\ncommit_sha: unknown\nchannel: beta"))).toEqual(
      [
        "schema_version missing or invalid",
        "commit_sha missing or invalid",
        "channel missing or invalid",
      ],
    );
  });

  it("checks JSON stamps the same way", () => {
    expect(provenanceProblems({ ...build, commit_sha: "b".repeat(40) }, build)).toEqual([
      `commit_sha is ${"b".repeat(40)}; this build is ${SHA}`,
    ]);
  });
});

describe("Markdown parity check", () => {
  const page = (path: string, mirror: string | undefined, title: string) => ({
    path,
    html: `${mirror ? `<link rel="alternate" type="text/markdown" href="/ai-skills/${mirror}">` : ""}<h1>${title}</h1>`,
  });

  it("maps each page to its own mirror", () => {
    expect(expectedMirror("docs/index.html")).toBe("docs.md");
    expect(expectedMirror("docs/adr/0001-x/index.html")).toBe("docs/adr/0001-x.md");
    expect(expectedMirror("skills/commit/index.html")).toBe("skills/commit.md");
  });

  it("passes when every sourced page and mirror pair up with matching titles", () => {
    expect(
      markdownParityProblems(
        [
          page("docs/index.html", "docs.md", "Documentation"),
          page("docs/glossary/index.html", "docs/glossary.md", "Engine &amp; glossary"),
          page("skills/commit/index.html", "skills/commit.md", "Commit"),
          page("skills/index.html", undefined, "Skills catalog"),
          page("index.html", undefined, "Home"),
        ],
        new Map([
          ["docs.md", "# Documentation\n"],
          ["docs/glossary.md", "# Engine & `glossary`\n"],
          ["skills/commit.md", "---\nname: commit\n---\n\n# Commit\n"],
        ]),
        "/ai-skills/",
      ),
    ).toEqual([]);
  });

  it("catches swapped alternates, empty mirrors, wrong titles and orphans", () => {
    expect(
      markdownParityProblems(
        [
          page("docs/glossary/index.html", "docs/artifacts.md", "Glossary"),
          page("docs/artifacts/index.html", "docs/glossary.md", "Artifacts"),
          page("docs/adr/index.html", "docs/adr.md", "Decisions"),
          page("docs/smoke-test/index.html", undefined, "Smoke"),
        ],
        new Map([
          ["docs/glossary.md", "# Glossary\n"],
          ["docs/artifacts.md", "# Artifacts\n"],
          ["docs/adr.md", "   \n"],
          ["docs/orphan.md", "# Orphan\n"],
        ]),
        "/ai-skills/",
      ),
    ).toEqual([
      "docs/glossary/index.html names /ai-skills/docs/artifacts.md as its alternate; expected /ai-skills/docs/glossary.md",
      'docs/artifacts.md title "Artifacts" differs from docs/glossary/index.html title "Glossary"',
      "docs/artifacts/index.html names /ai-skills/docs/glossary.md as its alternate; expected /ai-skills/docs/artifacts.md",
      'docs/glossary.md title "Glossary" differs from docs/artifacts/index.html title "Artifacts"',
      "docs/adr.md is empty",
      "docs/smoke-test/index.html has no Markdown alternate",
      "docs/orphan.md has no HTML page",
    ]);
  });

  it("reads titles from HTML and Markdown", () => {
    expect(htmlTitle('<h1 id="x">The <code>sk</code> &amp; more</h1>')).toBe("The sk & more");
    expect(mirrorTitle("---\nname: x\n---\n\n# The `sk` & more\n")).toBe("The sk & more");
  });
});

describe("same-site link resolution", () => {
  const files = new Set([
    "index.html",
    "docs/index.html",
    "docs/glossary/index.html",
    "docs.md",
    "docs/glossary.md",
    "docs/my guide/index.html",
    "docs/über/index.html",
    "catalog.json",
  ]);
  const resolveFrom = (href: string, from = "docs/index.html") =>
    resolveSiteLink(href, from, files, "/ai-skills/");

  it("resolves relative, absolute and production links inside the base", () => {
    expect(resolveFrom("glossary/#term")).toEqual({
      kind: "file",
      file: "docs/glossary/index.html",
      fragment: "term",
    });
    expect(resolveFrom("/ai-skills/docs/glossary.md", "docs.md")).toMatchObject({
      file: "docs/glossary.md",
    });
    expect(resolveFrom("https://lgtm-hq.github.io/ai-skills/catalog.json")).toMatchObject({
      file: "catalog.json",
    });
    expect(resolveFrom("https://example.com/x")).toEqual({ kind: "external" });
  });

  it("rejects relative links that escape the deployment base", () => {
    expect(resolveFrom("../../catalog.json")).toEqual({
      kind: "problem",
      problem: "../../catalog.json resolves outside the base /ai-skills/",
    });
    expect(resolveFrom("/catalog.json")).toMatchObject({ kind: "problem" });
  });

  it("decodes percent-encoded paths and reports malformed escapes", () => {
    expect(resolveFrom("/ai-skills/docs/my%20guide/")).toMatchObject({
      file: "docs/my guide/index.html",
    });
    expect(resolveFrom("%C3%BCber/")).toMatchObject({ file: "docs/über/index.html" });
    expect(resolveFrom("/ai-skills/docs/%E0%A4%A/")).toEqual({
      kind: "problem",
      problem: "/ai-skills/docs/%E0%A4%A/ has a malformed percent escape",
    });
  });

  it("reports relative mirror links that miss from the mirror's URL", () => {
    expect(resolveFrom("glossary.md", "docs.md")).toMatchObject({ kind: "problem" });
  });
});

describe("internal and artifact link checks", () => {
  const files = ["index.html", "docs/index.html", "docs/glossary/index.html", "docs.md"];
  const pages = [
    {
      path: "index.html",
      html: '<a href="/ai-skills/docs/">x</a><a href="#top">x</a><p id="top"></p>',
    },
    {
      path: "docs/index.html",
      html: '<a href="glossary/#term">x</a><a href="/ai-skills/docs.md">x</a>',
    },
    {
      path: "docs/glossary/index.html",
      html: '<h2 id="term"></h2><a href="https://e.x/#n">x</a>',
    },
  ];

  it("accepts HTML links that resolve", () => {
    expect(internalLinkProblems(pages, files, "/ai-skills/")).toEqual([]);
  });

  it("reports missing files, fragments and base escapes in HTML", () => {
    const broken = [
      {
        path: "index.html",
        html: '<a href="/ai-skills/nope/">x</a><a href="/ai-skills/docs/glossary/#gone">x</a><a href="/other/">x</a>',
      },
      { path: "docs/glossary/index.html", html: "" },
    ];
    expect(internalLinkProblems(broken, files, "/ai-skills/")).toEqual([
      "index.html: /ai-skills/nope/ does not resolve to a built file",
      "index.html: /ai-skills/docs/glossary/#gone names a missing fragment",
      "index.html: /other/ resolves outside the base /ai-skills/",
    ]);
  });

  it("extracts links from Markdown and text, skipping code but keeping in-page fragments", () => {
    const text = [
      "See [a](/ai-skills/docs/) and [b](#local).",
      "[ref]: https://lgtm-hq.github.io/ai-skills/docs.md",
      "Bare https://lgtm-hq.github.io/ai-skills/llms.txt.",
      "```",
      "[c](/ai-skills/in-code/)",
      "```",
    ].join("\n");
    expect(artifactHrefs(text)).toEqual([
      "/ai-skills/docs/",
      "#local",
      "https://lgtm-hq.github.io/ai-skills/docs.md",
      "https://lgtm-hq.github.io/ai-skills/llms.txt",
    ]);
  });

  it("reports broken absolute same-site links in agent artifacts", () => {
    const artifacts = new Map([
      ["llms.txt", "- [x](https://lgtm-hq.github.io/ai-skills/docs/missing.md)"],
      ["docs.md", "[g](/ai-skills/docs/glossary/#gone) [ok](/ai-skills/docs/glossary/#term)"],
    ]);
    expect(artifactLinkProblems(artifacts, pages, files, "/ai-skills/")).toEqual([
      "llms.txt: https://lgtm-hq.github.io/ai-skills/docs/missing.md does not resolve to a built file",
      "docs.md: /ai-skills/docs/glossary/#gone names a missing fragment",
    ]);
  });
});

describe("Markdown fragments", () => {
  const files = ["docs.md", "docs/artifacts.md", "docs/index.html", "docs/artifacts/index.html"];
  const pages = [
    {
      path: "docs/index.html",
      html: '<h1 id="documentation">D</h1><h2 id="guides">G</h2>',
    },
    {
      path: "docs/artifacts/index.html",
      html: '<h2 id="a&amp;b">x</h2><h2 id="offline">y</h2>',
    },
  ];
  const check = (text: string) =>
    artifactLinkProblems(new Map([["docs.md", text]]), pages, files, "/ai-skills/");

  it("checks a mirror's own #fragment links against its page", () => {
    expect(check("[ok](#guides)")).toEqual([]);
    expect(check("[x](#missing)")).toEqual(["docs.md: #missing names a missing fragment"]);
  });

  it("checks .md#fragment targets against the matching page's heading ids", () => {
    expect(check("[ok](/ai-skills/docs/artifacts.md#offline)")).toEqual([]);
    expect(check("[x](/ai-skills/docs/artifacts.md#missing)")).toEqual([
      "docs.md: /ai-skills/docs/artifacts.md#missing names a missing fragment",
    ]);
  });

  it("decodes HTML entities in ids and href attributes before comparing", () => {
    expect(decodeEntities("a&amp;b &#x27;c&#39; &lt;d&gt;")).toBe("a&b 'c' <d>");
    expect(check("[ok](/ai-skills/docs/artifacts.md#a&b)")).toEqual([]);
    expect(
      internalLinkProblems(
        [
          {
            path: "docs/artifacts/index.html",
            html: '<h2 id="a&amp;b"></h2><a href="#a&amp;b">x</a><a href="/ai-skills/docs/artifacts/?q=O&#x27;Brien">y</a>',
          },
        ],
        ["docs/artifacts/index.html"],
        "/ai-skills/",
      ),
    ).toEqual([]);
  });

  it("maps mirrors to their pages and sources", () => {
    expect(mirrorPage("docs.md")).toBe("docs/index.html");
    expect(mirrorPage("skills/rebase.md")).toBe("skills/rebase/index.html");
    expect(mirrorSource("docs.md", repoRoot)).toBe("docs/README.md");
    expect(mirrorSource("docs/adr.md", repoRoot)).toBe("docs/adr/README.md");
    expect(mirrorSource("docs/glossary.md", repoRoot)).toBe("docs/glossary.md");
    expect(mirrorSource("skills/rebase.md", repoRoot)).toBe("skills/rebase/SKILL.md");
    expect(mirrorSource("docs/missing.md", repoRoot)).toBeUndefined();
  });
});

describe("mirror content against its source", () => {
  const mirror = "skills/rebase.md";
  const expected = expectedMirrorText(mirror, repoRoot, "/ai-skills/") ?? "";
  const page = {
    path: "skills/rebase/index.html",
    html: `<link rel="alternate" type="text/markdown" href="/ai-skills/${mirror}"><h1>${mirrorTitle(expected)}</h1>`,
  };
  const problems = (text: string) =>
    markdownParityProblems([page], new Map([[mirror, text]]), "/ai-skills/", (path) =>
      expectedMirrorText(path, repoRoot, "/ai-skills/"),
    );

  it("accepts the source with link rewrites applied", () => {
    expect(expected).toMatch(/^---\nname: rebase\n/);
    expect(problems(expected)).toEqual([]);
  });

  it("rejects a mirror truncated to its H1", () => {
    expect(problems(`# ${mirrorTitle(expected)}\n`)).toEqual([
      `${mirror} differs from its source after link rewrites`,
    ]);
  });

  it("rejects a mirror that lost its frontmatter", () => {
    const withoutFrontmatter = expected.replace(/^---\n[\s\S]*?\n---\n/, "");
    expect(withoutFrontmatter).not.toBe(expected);
    expect(problems(withoutFrontmatter)).toEqual([
      `${mirror} differs from its source after link rewrites`,
    ]);
  });
});

describe("literal examples and protocol-relative links", () => {
  const files = ["docs.md", "docs/artifacts.md", "docs/index.html", "docs/artifacts/index.html"];
  const pages = [
    { path: "docs/index.html", html: '<h1 id="documentation">D</h1>' },
    { path: "docs/artifacts/index.html", html: '<h2 id="offline">y</h2>' },
  ];
  const check = (text: string) =>
    artifactLinkProblems(new Map([["docs.md", text]]), pages, files, "/ai-skills/");

  it("ignores links inside inline code, on one line or across lines", () => {
    expect(check("Example: `[x](#missing)`")).toEqual([]);
    expect(check("Example: `see\n[x](#missing)\nhere`")).toEqual([]);
    expect(check("Example: ``[x](#missing) `tick` ``")).toEqual([]);
    expect(check("```md\n[x](#missing)\n```")).toEqual([]);
  });

  it("still checks the same link outside code", () => {
    expect(check("Example: `[x](#missing)` and [x](#missing)")).toEqual([
      "docs.md: #missing names a missing fragment",
    ]);
    expect(check("`see\n[x](#ok)\nhere`\n\n[x](#missing)")).toEqual([
      "docs.md: #missing names a missing fragment",
    ]);
  });

  it("checks protocol-relative and absolute same-origin links", () => {
    const all = new Set(files);
    expect(
      resolveSiteLink(
        "//lgtm-hq.github.io/ai-skills/docs/artifacts.md",
        "docs.md",
        all,
        "/ai-skills/",
      ),
    ).toMatchObject({
      file: "docs/artifacts.md",
    });
    expect(
      resolveSiteLink("//lgtm-hq.github.io/ai-skills/missing/", "docs.md", all, "/ai-skills/"),
    ).toEqual({
      kind: "problem",
      problem: "//lgtm-hq.github.io/ai-skills/missing/ does not resolve to a built file",
    });
    expect(
      resolveSiteLink("https://lgtm-hq.github.io/other/", "docs.md", all, "/ai-skills/"),
    ).toEqual({
      kind: "problem",
      problem: "https://lgtm-hq.github.io/other/ resolves outside the base /ai-skills/",
    });
    expect(resolveSiteLink("//example.com/x", "docs.md", all, "/ai-skills/")).toEqual({
      kind: "external",
    });
    expect(
      internalLinkProblems(
        [
          {
            path: "docs/index.html",
            html: '<a href="//lgtm-hq.github.io/ai-skills/missing/">x</a>',
          },
        ],
        files,
        "/ai-skills/",
      ),
    ).toEqual([
      "docs/index.html: //lgtm-hq.github.io/ai-skills/missing/ does not resolve to a built file",
    ]);
  });
});

describe("published catalog schema", () => {
  const schema = JSON.stringify(catalogJsonSchema(), null, 2);
  const catalog = {
    schema_version: 1,
    version: "0.34.0",
    commit_sha: SHA,
    channel: "main-unreleased",
    source: {
      repository: "https://github.com/lgtm-hq/ai-skills",
      files: ["ai-skills.yaml"],
    },
    counts: { bundles: 0, skills: 0, ungrouped_skills: 0, vendors: 0 },
    bundles: [],
    ungrouped: [],
    skills: [],
    vendors: [],
  };

  it("accepts a catalog that the published schema validates", () => {
    expect(publishedSchemaProblems(schema, catalog)).toEqual([]);
  });

  it("rejects an unparsable or altered schema artifact", () => {
    expect(publishedSchemaProblems("{not json", catalog)).toEqual([
      "catalog.schema.json is not valid JSON",
    ]);
    const altered = JSON.parse(schema) as {
      properties: { channel: { enum: string[] } };
    };
    altered.properties.channel.enum = ["released"];
    const problems = publishedSchemaProblems(JSON.stringify(altered), catalog);
    expect(problems[0]).toBe(
      "catalog.schema.json differs from the schema generated from the source",
    );
    expect(problems[1]).toMatch(/^catalog.json fails the published catalog.schema.json/);
  });

  it("rejects a catalog the published schema does not accept", () => {
    const problems = publishedSchemaProblems(schema, { ...catalog, channel: "beta" });
    expect(problems).toHaveLength(1);
    expect(problems[0]).toMatch(/^catalog.json fails the published catalog.schema.json/);
  });
});
