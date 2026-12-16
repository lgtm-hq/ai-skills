import { describe, expect, it } from "vitest";
import { resolveRepoHref } from "./rehype-repo-links";
import {
  docIdFromPath,
  githubUrl,
  isPublishedDoc,
  joinBase,
  markdownRoute,
  siteRouteForRepoPath,
} from "./routes";

describe("doc routes", () => {
  it.each([
    ["README.md", "index"],
    ["adr/README.md", "adr"],
    ["parity/README.md", "parity"],
    ["glossary.md", "glossary"],
    ["adr/0001-plugin-canonical-atomic-selection.md", "adr/0001-plugin-canonical-atomic-selection"],
  ])("maps docs/%s to id %s", (path, id) => {
    expect(docIdFromPath(path)).toBe(id);
  });

  it("keeps working evidence off the site", () => {
    expect(isPublishedDoc("research/install-plane-distribution.md")).toBe(false);
    expect(isPublishedDoc("parity/probe-log.md")).toBe(false);
    expect(isPublishedDoc("parity/evidence-format.md")).toBe(true);
    expect(isPublishedDoc("parity/evidence/codex/skill-user-native-plugin.yaml")).toBe(false);
  });

  it("maps repository files to site routes or nothing", () => {
    expect(siteRouteForRepoPath("docs/README.md")).toBe("docs/");
    expect(siteRouteForRepoPath("docs/adr/README.md")).toBe("docs/adr/");
    expect(siteRouteForRepoPath("skills/commit/SKILL.md")).toBe("skills/commit/");
    expect(siteRouteForRepoPath("docs/parity/probe-log.md")).toBeNull();
    expect(siteRouteForRepoPath("CONTRIBUTING.md")).toBeNull();
  });

  it("builds mirrors, base paths and GitHub URLs", () => {
    expect(markdownRoute("docs/")).toBe("docs.md");
    expect(markdownRoute("docs/adr/0005-collision-doctrine/")).toBe(
      "docs/adr/0005-collision-doctrine.md",
    );
    expect(() => markdownRoute("/")).toThrow();
    expect(joinBase("/ai-skills/", "/docs/")).toBe("/ai-skills/docs/");
    expect(joinBase("/", "docs/")).toBe("/docs/");
    expect(githubUrl("docs/research/", true)).toBe(
      "https://github.com/lgtm-hq/ai-skills/tree/main/docs/research",
    );
  });
});

describe("repository link rewriting", () => {
  const options = { base: "/ai-skills/", repoRoot: "/repo" };
  const source = "/repo/docs/parity/README.md";

  it("routes published docs and keeps fragments", () => {
    expect(resolveRepoHref("evidence-format.md#cursor-ide", source, options)).toBe(
      "/ai-skills/docs/parity/evidence-format/#cursor-ide",
    );
    expect(resolveRepoHref("../adr/0009-capabilities-and-parity.md", source, options)).toBe(
      "/ai-skills/docs/adr/0009-capabilities-and-parity/",
    );
    expect(resolveRepoHref("../../skills/commit/SKILL.md", source, options)).toBe(
      "/ai-skills/skills/commit/",
    );
  });

  it("sends unpublished and non-Markdown files to GitHub", () => {
    expect(resolveRepoHref("probe-log.md#d004", source, options)).toBe(
      "https://github.com/lgtm-hq/ai-skills/blob/main/docs/parity/probe-log.md#d004",
    );
    expect(resolveRepoHref("../../CONTRIBUTING.md", source, options)).toBe(
      "https://github.com/lgtm-hq/ai-skills/blob/main/CONTRIBUTING.md",
    );
    expect(resolveRepoHref("../../research/", source, options)).toBe(
      "https://github.com/lgtm-hq/ai-skills/tree/main/research",
    );
  });

  it("leaves external, fragment and escaping links alone", () => {
    for (const href of ["https://example.com/x.md", "#local", "mailto:a@b.c", "../../../x.md"]) {
      expect(resolveRepoHref(href, source, options)).toBeNull();
    }
    expect(resolveRepoHref("glossary.md", undefined, options)).toBeNull();
  });
});
