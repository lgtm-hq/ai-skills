/**
 * Instruction role: always-on, glob-scoped or on-request guidance.
 *
 * Pure conversion from a source dialect to one host format. Each format
 * states the activation the host delivers, so a format that cannot express
 * the source's scope reports the loss instead of silently widening it.
 */
import type { Activation, Projection, ProjectedFile, Semantics } from "./semantics.ts";
import { diffSemantics, joinFrontmatter, splitFrontmatter, stringList } from "./semantics.ts";

/** Source dialects an instruction can be read from (artifact index). */
export const INSTRUCTION_DIALECTS = ["markdown-instruction", "cursor-rule"] as const;

/** Host formats an instruction can be written in. */
export type InstructionFormat =
  /** Cursor `.mdc` rule: `alwaysApply`, `globs` or an on-request description. */
  | "cursor-rule"
  /** Body inside a shared always-on file (`AGENTS.md`) as a marker block. */
  | "agents-md";

/** An instruction's payload fields. */
export interface ParsedInstruction {
  activation: Activation;
  description: string | null;
  body: string;
}

/**
 * Read an instruction in its source dialect.
 *
 * `markdown-instruction` is always-on unless its frontmatter scopes it with
 * `paths`/`globs`, or sets `alwaysApply: false` (on-request). A
 * `cursor-rule` follows Cursor's rule types.
 *
 * @throws {Error} For an unknown dialect or malformed fields.
 */
export function parseInstruction(text: string, dialect: string, label: string): ParsedInstruction {
  if (!(INSTRUCTION_DIALECTS as readonly string[]).includes(dialect)) {
    throw new Error(`${label}: instruction dialect ${dialect} has no projection`);
  }
  const { body, data } = splitFrontmatter(text, label);
  const description = typeof data.description === "string" ? data.description.trim() : null;
  const globs = [
    ...(stringList(data.globs, `${label}: globs`) ?? []),
    ...(stringList(data.paths, `${label}: paths`) ?? []),
  ];
  if (data.alwaysApply !== undefined && typeof data.alwaysApply !== "boolean") {
    throw new Error(`${label}: alwaysApply must be true or false`);
  }
  let activation: Activation;
  if (globs.length > 0 && data.alwaysApply !== true) {
    activation = { globs, kind: "glob" };
  } else if (
    data.alwaysApply === true ||
    (dialect === "markdown-instruction" && data.alwaysApply === undefined)
  ) {
    activation = { kind: "always" };
  } else {
    activation = { description: description ?? "", kind: "on-request" };
  }
  return { activation, body, description };
}

/**
 * Write an instruction in a host format.
 *
 * @returns The file entry and the activation loss, if any.
 */
export function projectInstruction(
  instruction: ParsedInstruction,
  format: InstructionFormat,
): Projection<ProjectedFile> {
  const source: Semantics = {
    activation: instruction.activation,
    invocation: null,
    permissions: null,
  };
  if (format === "agents-md") {
    // A shared AGENTS.md is read in full on every request: always-on.
    return {
      lost: diffSemantics(source, { ...source, activation: { kind: "always" } }),
      output: { content: instruction.body.replace(/^\n+/, ""), suffix: "" },
    };
  }
  const { activation } = instruction;
  const split =
    activation.kind === "glob" ? activation.globs.find((glob) => glob.includes(",")) : undefined;
  if (split !== undefined) {
    // Cursor splits `globs` on commas: `{a,b}` would become two other globs.
    throw new Error(
      `glob ${JSON.stringify(split)} contains a comma, which Cursor's comma-separated ` +
        "globs cannot carry; list each pattern separately",
    );
  }
  const description =
    activation.kind === "on-request" ? activation.description : (instruction.description ?? "");
  const content = joinFrontmatter(
    [
      ["description", description === "" ? undefined : description],
      // Cursor reads one comma-separated string; it is quoted whenever a
      // pattern would otherwise parse as a YAML alias, collection or comment.
      ["globs", activation.kind === "glob" ? activation.globs.join(",") : undefined],
      ["alwaysApply", activation.kind === "always"],
    ],
    instruction.body,
  );
  return { lost: [], output: { content, suffix: ".mdc" } };
}
