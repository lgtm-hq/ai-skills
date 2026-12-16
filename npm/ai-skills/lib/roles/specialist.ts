/**
 * Specialist role: a delegated agent with its own instructions and tool
 * restrictions.
 *
 * Pure conversion from a source dialect to one host format. A format that
 * cannot carry the source's tool restriction reports a permissions loss.
 */
import type { Projection, ProjectedFile, Semantics } from "./semantics.ts";
import { diffSemantics, joinFrontmatter, splitFrontmatter, stringList } from "./semantics.ts";

/** Source dialects a specialist can be read from (artifact index). */
export const SPECIALIST_DIALECTS = ["claude-code-agent"] as const;

/** Host formats a specialist can be written in. */
export type SpecialistFormat =
  /**
   * Cursor agent file (`agents/<id>.md`): name, description and body. Tool
   * restrictions are not carried; no evidence shows Cursor enforcing them.
   */
  "cursor-agent";

/** A specialist's payload fields. */
export interface ParsedSpecialist {
  name: string;
  description: string;
  /** Restriction clauses (`tools: Read, Grep`), or null when unrestricted. */
  permissions: string[] | null;
  body: string;
}

/** Frontmatter keys that restrict what a specialist may do. */
const RESTRICTIONS = ["tools", "disallowedTools", "permissionMode"] as const;

/**
 * Read a specialist in its source dialect.
 *
 * @throws {Error} For an unknown dialect or missing name/description.
 */
export function parseSpecialist(text: string, dialect: string, label: string): ParsedSpecialist {
  if (!(SPECIALIST_DIALECTS as readonly string[]).includes(dialect)) {
    throw new Error(`${label}: specialist dialect ${dialect} has no projection`);
  }
  const { body, data } = splitFrontmatter(text, label);
  if (typeof data.description !== "string" || data.description.trim() === "") {
    throw new Error(`${label}: a specialist needs a description`);
  }
  if (data.name !== undefined && typeof data.name !== "string") {
    throw new Error(`${label}: name must be a string`);
  }
  const clauses: string[] = [];
  for (const key of RESTRICTIONS) {
    const value = data[key];
    if (value === undefined || value === null) {
      continue;
    }
    const items =
      key === "permissionMode" ? [String(value)] : stringList(value, `${label}: ${key}`)!;
    clauses.push(`${key}: ${items.join(", ")}`);
  }
  return {
    body,
    description: data.description.trim(),
    name: typeof data.name === "string" ? data.name : "",
    permissions: clauses.length > 0 ? clauses : null,
  };
}

/**
 * Write a specialist in a host format.
 *
 * @param name Destination name, used when the source names none.
 * @returns The file entry and the permissions loss, if any.
 */
export function projectSpecialist(
  specialist: ParsedSpecialist,
  format: SpecialistFormat,
  name: string,
): Projection<ProjectedFile> {
  const source: Semantics = {
    activation: null,
    invocation: null,
    permissions: specialist.permissions,
  };
  switch (format) {
    case "cursor-agent":
      return {
        lost: diffSemantics(source, { ...source, permissions: null }),
        output: {
          content: joinFrontmatter(
            [
              ["name", specialist.name === "" ? name : specialist.name],
              ["description", specialist.description],
            ],
            specialist.body,
          ),
          suffix: ".md",
        },
      };
  }
}
