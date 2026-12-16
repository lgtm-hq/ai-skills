import { describe, expect, test } from "bun:test";
import { readFile } from "node:fs/promises";
import { join } from "node:path";

import { SEMANTIC_FIELDS } from "../lib/adapters/types.ts";
import { PACKAGE_ROOT } from "../lib/paths.ts";
import { parseInstruction, projectInstruction } from "../lib/roles/instruction.ts";
import {
  diffSemantics,
  gateProjection,
  ProjectionRejectedError,
  qualifiedId,
  splitFrontmatter,
} from "../lib/roles/semantics.ts";
import type { GateSubject } from "../lib/roles/semantics.ts";
import { skillInvocation } from "../lib/roles/skill.ts";
import { parseSpecialist, projectSpecialist } from "../lib/roles/specialist.ts";
import { parseWorkflow, projectWorkflow } from "../lib/roles/workflow.ts";

const FIXTURES = join(PACKAGE_ROOT, "test", "fixtures", "roles");

function fixture(name: string): Promise<string> {
  return readFile(join(FIXTURES, name), "utf8");
}

const SUBJECT: GateSubject = {
  host: "cursor",
  id: "sweep-prs",
  mode: "user-explode",
  owner: "ai-skills",
  publisher: "lgtm-hq",
  role: "workflow",
  scope: "user",
};

describe("semantic diff", () => {
  test("user-only → model-invocable widens; the reverse narrows", () => {
    const user = { activation: null, invocation: "user-only" as const, permissions: null };
    const model = { ...user, invocation: "model" as const };
    expect(diffSemantics(user, model)).toEqual([
      { effect: "widening", field: "invocation", from: "user-only", to: "model-invocable" },
    ]);
    expect(diffSemantics(model, user)).toEqual([
      { effect: "narrowing", field: "invocation", from: "model-invocable", to: "user-only" },
    ]);
    expect(diffSemantics(user, user)).toEqual([]);
  });

  test("glob-scoped or on-request → always-on widens; always-on → glob narrows", () => {
    const glob = {
      activation: { globs: ["src/**"], kind: "glob" as const },
      invocation: null,
      permissions: null,
    };
    const always = { ...glob, activation: { kind: "always" as const } };
    const onRequest = { ...glob, activation: { description: "x", kind: "on-request" as const } };
    expect(diffSemantics(glob, always)[0]).toMatchObject({
      effect: "widening",
      field: "activation",
      from: "glob-scoped (src/**)",
      to: "always-on",
    });
    expect(diffSemantics(onRequest, always)[0]?.effect).toBe("widening");
    expect(diffSemantics(always, glob)[0]?.effect).toBe("narrowing");
    const fewer = { ...glob, activation: { globs: ["src/a/**"], kind: "glob" as const } };
    expect(diffSemantics(glob, fewer)[0]?.effect).toBe("widening");
    const subset = {
      ...glob,
      activation: { globs: ["src/**", "lib/**"], kind: "glob" as const },
    };
    expect(diffSemantics(subset, glob)[0]?.effect).toBe("narrowing");
  });

  test("dropping a tool restriction widens; adding one narrows", () => {
    const restricted = { activation: null, invocation: null, permissions: ["tools: Read"] };
    const open = { ...restricted, permissions: null };
    expect(diffSemantics(restricted, open)[0]).toMatchObject({
      effect: "widening",
      field: "permissions",
      to: "unrestricted",
    });
    expect(diffSemantics(open, restricted)[0]?.effect).toBe("narrowing");
    expect(
      diffSemantics(restricted, { ...restricted, permissions: ["tools: Bash"] })[0]?.effect,
    ).toBe("widening");
  });
});

describe("strict gate", () => {
  const widening = diffSemantics(
    { activation: null, invocation: "user-only", permissions: null },
    { activation: null, invocation: "model", permissions: null },
  );

  test("rejects an unaccepted widening loss with the capability, host, mode and options", () => {
    let error: unknown;
    try {
      gateProjection(SUBJECT, widening, [], ["--mode repo-materialize --scope project"]);
    } catch (caught) {
      error = caught;
    }
    expect(error).toBeInstanceOf(ProjectionRejectedError);
    const message = (error as Error).message;
    expect(message).toBe(
      "✖ lgtm-hq/ai-skills:workflow/sweep-prs → cursor (user-explode, user):\n" +
        "  lost invocation restriction (user-only → model-invocable); strict projection rejects.\n" +
        "  Options: --mode repo-materialize --scope project, or accept the loss with an " +
        "overrides.projection entry (capability: lgtm-hq/ai-skills:workflow/sweep-prs, " +
        "field: invocation) in the repository's ai-skills.yaml, or exclude the capability.",
    );
  });

  test("an acceptance must name the same capability and field", () => {
    for (const acceptances of [
      [{ capability: "lgtm-hq/ai-skills:workflow/sweep-prs", field: "activation" as const }],
      [{ capability: "lgtm-hq/ai-skills:workflow/other", field: "invocation" as const }],
      [{ capability: "other/ai-skills:workflow/sweep-prs", field: "invocation" as const }],
    ]) {
      expect(() => gateProjection(SUBJECT, widening, acceptances)).toThrow(ProjectionRejectedError);
    }
  });

  test("only the exact fully qualified capability ID accepts a loss", () => {
    // Bare, package-relative and package-only IDs are not consent.
    for (const capability of [
      "sweep-prs",
      "ai-skills:workflow/sweep-prs",
      "lgtm-hq/ai-skills",
      "lgtm-hq/ai-skills:resource/sweep-prs",
      "LGTM-HQ/ai-skills:workflow/sweep-prs",
    ]) {
      expect(() =>
        gateProjection(SUBJECT, widening, [{ capability, field: "invocation" }]),
      ).toThrow(ProjectionRejectedError);
    }
    // Without a known publisher no acceptance can name the capability.
    const { publisher: _publisher, ...unpublished } = SUBJECT;
    expect(() =>
      gateProjection(unpublished, widening, [
        { capability: "lgtm-hq/ai-skills:workflow/sweep-prs", field: "invocation" },
        { capability: "ai-skills:workflow/sweep-prs", field: "invocation" },
      ]),
    ).toThrow(ProjectionRejectedError);
  });

  test("an accepted widening loss is recorded as partial with the field", () => {
    const record = gateProjection(SUBJECT, widening, [
      { capability: "lgtm-hq/ai-skills:workflow/sweep-prs", field: "invocation" },
    ]);
    expect(record).toEqual({
      accepted: widening,
      capability: "lgtm-hq/ai-skills:workflow/sweep-prs",
      host: "cursor",
      id: "sweep-prs",
      mode: "user-explode",
      narrowed: [],
      owner: "ai-skills",
      role: "workflow",
      scope: "user",
      state: "partial",
    });
  });

  test("a project request delivered user-wide is refused whatever is accepted", () => {
    const project = { ...SUBJECT, effectiveScope: "user" as const, scope: "project" as const };
    const every = SEMANTIC_FIELDS.map((field) => ({
      capability: "lgtm-hq/ai-skills:workflow/sweep-prs",
      field,
    }));
    let error: unknown;
    try {
      gateProjection(project, widening, every);
    } catch (caught) {
      error = caught;
    }
    expect(error).toBeInstanceOf(ProjectionRejectedError);
    expect((error as ProjectionRejectedError).losses).toEqual([
      { effect: "widening", field: "scope", from: "project", to: "user" },
    ]);
    expect((error as Error).message).toContain("install it at user scope explicitly (--global)");
    // The same route at user scope delivers where asked: no scope loss.
    const user = { ...SUBJECT, effectiveScope: "user" as const, scope: "user" as const };
    expect(gateProjection(user, []).state).toBe("supported");
  });

  test("narrowing passes without an acceptance and reports partial; no loss is supported", () => {
    const narrowing = diffSemantics(
      { activation: null, invocation: "model", permissions: null },
      { activation: null, invocation: "user-only", permissions: null },
    );
    const record = gateProjection(SUBJECT, narrowing);
    expect(record.state).toBe("partial");
    expect(record.narrowed.map((loss) => loss.field)).toEqual(["invocation"]);
    expect(gateProjection(SUBJECT, []).state).toBe("supported");
  });

  test("qualified IDs fall back to the package when the publisher is unknown", () => {
    const { publisher: _publisher, ...rest } = SUBJECT;
    expect(qualifiedId(rest)).toBe("ai-skills:workflow/sweep-prs");
  });
});

describe("role parsing and projection", () => {
  test("instruction activation is read per dialect", async () => {
    expect(
      parseInstruction(await fixture("always.md"), "markdown-instruction", "x").activation,
    ).toEqual({ kind: "always" });
    expect(
      parseInstruction(await fixture("glob-scoped.md"), "markdown-instruction", "x").activation,
    ).toEqual({ globs: ["src/**/*.ts", "test/**/*.ts"], kind: "glob" });
    expect(
      parseInstruction(await fixture("on-request.mdc"), "cursor-rule", "x").activation,
    ).toEqual({
      description: "Database migration guidance",
      kind: "on-request",
    });
    expect(() => parseInstruction("x", "mystery", "x")).toThrow("has no projection");
    expect(() =>
      parseInstruction("---\nalwaysApply: yes please\n---\n", "cursor-rule", "x"),
    ).toThrow("alwaysApply must be true or false");
  });

  test("glob values round-trip as valid YAML whatever they start with", () => {
    for (const globs of [["*.ts"], ["**/*.ts"], ["[ab].md"], ["{src}/**"], ["#x", "a: b"]]) {
      const source = `---\npaths: ${JSON.stringify(globs)}\n---\nBody\n`;
      const rule = projectInstruction(
        parseInstruction(source, "markdown-instruction", "x"),
        "cursor-rule",
      );
      const { data } = splitFrontmatter(rule.output.content, "rule");
      expect(data.globs).toBe(globs.join(","));
      expect(parseInstruction(rule.output.content, "cursor-rule", "x").activation).toEqual({
        globs,
        kind: "glob",
      });
    }
  });

  test("a glob with a comma is refused rather than split into other globs", () => {
    const source = '---\npaths: ["{src,test}/**"]\n---\nBody\n';
    expect(() =>
      projectInstruction(parseInstruction(source, "markdown-instruction", "x"), "cursor-rule"),
    ).toThrow("contains a comma");
  });

  test("CR and CRLF line endings never hide a scope or a restriction", () => {
    for (const newline of ["\r", "\r\n"]) {
      const text = ["---", "paths: [src/**]", "---", "Body", ""].join(newline);
      expect(parseInstruction(text, "markdown-instruction", "x").activation).toEqual({
        globs: ["src/**"],
        kind: "glob",
      });
      const skill = ["---", "name: x", "disable-model-invocation: true", "---", "Body"].join(
        newline,
      );
      expect(skillInvocation(skill)).toBe("user-only");
      // Not strict YAML either: the line scan normalizes the same way.
      expect(
        skillInvocation(["---", "a: [", "disable-model-invocation: true", "---", ""].join(newline)),
      ).toBe("user-only");
    }
  });

  test("a Cursor rule keeps activation; AGENTS.md widens anything not always-on", async () => {
    const glob = parseInstruction(await fixture("glob-scoped.md"), "markdown-instruction", "x");
    const rule = projectInstruction(glob, "cursor-rule");
    expect(rule.lost).toEqual([]);
    expect(rule.output.suffix).toBe(".mdc");
    expect(rule.output.content).toBe(
      '---\nglobs: "src/**/*.ts,test/**/*.ts"\nalwaysApply: false\n---\n# TypeScript rules\n\nUse strict mode.\n',
    );
    expect(projectInstruction(glob, "agents-md").lost[0]).toMatchObject({
      effect: "widening",
      field: "activation",
    });
    const always = parseInstruction(await fixture("always.md"), "markdown-instruction", "x");
    expect(projectInstruction(always, "agents-md")).toEqual({
      lost: [],
      output: { content: "# Team conventions\n\nPrefer small, reviewed changes.\n", suffix: "" },
    });
  });

  test("a Cursor agent drops tool restrictions and reports the loss", async () => {
    const auditor = parseSpecialist(await fixture("auditor.md"), "claude-code-agent", "x");
    expect(auditor.permissions).toEqual(["tools: Read, Grep, Glob"]);
    const projected = projectSpecialist(auditor, "cursor-agent", "auditor");
    expect(projected.lost).toEqual([
      {
        effect: "widening",
        field: "permissions",
        from: "restricted (tools: Read, Grep, Glob)",
        to: "unrestricted",
      },
    ]);
    expect(projected.output.content).not.toContain("tools:");
    const reviewer = parseSpecialist(await fixture("reviewer.md"), "claude-code-agent", "x");
    expect(projectSpecialist(reviewer, "cursor-agent", "reviewer").lost).toEqual([]);
    expect(() => parseSpecialist("---\nname: x\n---\n", "claude-code-agent", "x")).toThrow(
      "needs a description",
    );
  });

  test("a Cursor command keeps user-only invocation and narrows model-invocable workflows", async () => {
    const ship = parseWorkflow(await fixture("ship.md"), "claude-code-command", "x");
    expect(ship.invocation).toBe("user-only");
    expect(projectWorkflow(ship, "cursor-command").lost).toEqual([]);
    const summarize = parseWorkflow(await fixture("summarize.md"), "claude-code-command", "x");
    expect(projectWorkflow(summarize, "cursor-command").lost).toEqual([
      { effect: "narrowing", field: "invocation", from: "model-invocable", to: "user-only" },
    ]);
    const deploy = parseWorkflow(await fixture("deploy.md"), "claude-code-command", "x");
    expect(projectWorkflow(deploy, "cursor-command").lost).toEqual([
      {
        effect: "widening",
        field: "permissions",
        from: "restricted (allowed-tools: Bash(git push:*))",
        to: "unrestricted",
      },
    ]);
    expect(() =>
      parseWorkflow(
        "---\ndescription: x\ndisable-model-invocation: maybe\n---\n",
        "claude-code-command",
        "x",
      ),
    ).toThrow("must be true or false");
  });

  test("skill invocation is read from strict and loose frontmatter", () => {
    expect(skillInvocation("---\nname: a\ndisable-model-invocation: true\n---\n")).toBe(
      "user-only",
    );
    expect(skillInvocation("---\nname: a\n---\n")).toBe("model");
    expect(skillInvocation("# no frontmatter\n")).toBe("model");
    // Not strict YAML (an unquoted colon in a value), still restricted.
    expect(
      skillInvocation("---\ndescription: a: b: c\ndisable-model-invocation: true\n---\n"),
    ).toBe("user-only");
  });

  test("frontmatter must be a mapping", () => {
    expect(() => splitFrontmatter("---\n- a\n---\n", "x")).toThrow("must be a mapping");
    expect(splitFrontmatter("body", "x")).toEqual({ body: "body", data: {}, present: false });
  });
});
