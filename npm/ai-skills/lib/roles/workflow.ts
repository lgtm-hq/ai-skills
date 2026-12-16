/**
 * Workflow role: a procedure invoked by name, with declared invocation
 * semantics.
 *
 * Pure conversion from a source dialect to one host format. Workflows are
 * delivered only through user-invoked routes: a format that lets the model
 * invoke a user-only workflow would widen it, and none is registered.
 */
import type { Invocation, Projection, ProjectedFile, Semantics } from "./semantics.ts";
import { diffSemantics, joinFrontmatter, splitFrontmatter, stringList } from "./semantics.ts";

/** Source dialects a workflow can be read from (artifact index). */
export const WORKFLOW_DIALECTS = ["claude-code-command"] as const;

/** Host formats a workflow can be written in. */
export type WorkflowFormat =
  /** Cursor command (`commands/<id>.md`): run only when the user types `/<id>`. */
  "cursor-command";

/** A workflow's payload fields. */
export interface ParsedWorkflow {
  description: string;
  invocation: Invocation;
  /** `allowed-tools` clause, or null when unrestricted. */
  permissions: string[] | null;
  body: string;
}

/**
 * Read a workflow in its source dialect. A Claude Code command is invocable
 * by both the model and the user unless it sets
 * `disable-model-invocation: true` (user-only) or `user-invocable: false`
 * (model-only).
 *
 * @throws {Error} For an unknown dialect, a missing description, or a
 *   command that would be invocable by no one.
 */
export function parseWorkflow(text: string, dialect: string, label: string): ParsedWorkflow {
  if (!(WORKFLOW_DIALECTS as readonly string[]).includes(dialect)) {
    throw new Error(`${label}: workflow dialect ${dialect} has no projection`);
  }
  const { body, data } = splitFrontmatter(text, label);
  if (typeof data.description !== "string" || data.description.trim() === "") {
    throw new Error(`${label}: a workflow needs a description`);
  }
  const flag = data["disable-model-invocation"];
  if (flag !== undefined && typeof flag !== "boolean") {
    throw new Error(`${label}: disable-model-invocation must be true or false`);
  }
  const userInvocable = data["user-invocable"];
  if (userInvocable !== undefined && typeof userInvocable !== "boolean") {
    throw new Error(`${label}: user-invocable must be true or false`);
  }
  if (flag === true && userInvocable === false) {
    throw new Error(
      `${label}: disable-model-invocation: true with user-invocable: false leaves no invoker`,
    );
  }
  const tools = stringList(data["allowed-tools"], `${label}: allowed-tools`);
  return {
    body,
    description: data.description.trim(),
    invocation: flag === true ? "user-only" : userInvocable === false ? "model-only" : "model",
    permissions: tools === null ? null : [`allowed-tools: ${tools.join(", ")}`],
  };
}

/**
 * Write a workflow in a host format.
 *
 * @returns The file entry and its losses: a model-invocable workflow
 *   delivered as a user-only command is narrowed; a model-only workflow
 *   becoming user-invocable, or a dropped tool restriction, is widening.
 */
export function projectWorkflow(
  workflow: ParsedWorkflow,
  format: WorkflowFormat,
): Projection<ProjectedFile> {
  const source: Semantics = {
    activation: null,
    invocation: workflow.invocation,
    permissions: workflow.permissions,
  };
  switch (format) {
    case "cursor-command":
      return {
        lost: diffSemantics(source, {
          activation: null,
          invocation: "user-only",
          permissions: null,
        }),
        output: {
          content: joinFrontmatter([["description", workflow.description]], workflow.body),
          suffix: ".md",
        },
      };
  }
}
