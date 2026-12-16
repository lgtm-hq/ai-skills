/**
 * Semantic-change rules for role projection (ADR 0009, #583).
 *
 * A projection converts one capability into a host's format and returns
 * `{output, lost}`: the fields the host delivers differently from the
 * source. Losses that widen behavior (a user-only workflow becoming
 * model-invocable, a glob-scoped instruction becoming always-on, a dropped
 * tool restriction) reject the plan unless an `overrides.projection` entry
 * names that capability and field. A warning never authorizes widening.
 * Narrowing losses are allowed and reported as `partial`.
 */
import { parse } from "yaml";

import type {
  CellState,
  HostId,
  Mode,
  ProjectionAcceptance,
  ProjectionRecord,
  Role,
  Scope,
  SemanticField,
  SemanticLoss,
} from "../adapters/types.ts";

/**
 * Who may invoke a capability: both the model and the user (`model`), the
 * user only, or the model only (`user-invocable: false`).
 */
export type Invocation = "model" | "user-only" | "model-only";

/** The invokers each invocation state allows. */
const INVOKERS: Record<Invocation, ReadonlySet<"model" | "user">> = {
  model: new Set(["model", "user"]),
  "model-only": new Set(["model"]),
  "user-only": new Set(["user"]),
};

/** When an instruction is in effect. */
export type Activation =
  | { kind: "always" }
  | { kind: "glob"; globs: string[] }
  | { kind: "on-request"; description: string };

/**
 * Semantics of a capability, as authored or as a host delivers it. `null`
 * means the field does not apply to the role (an instruction has no
 * invocation; a workflow has no activation). `permissions: null` means
 * unrestricted.
 */
export interface Semantics {
  invocation: Invocation | null;
  activation: Activation | null;
  permissions: string[] | null;
}

/** A projection's result: the host's output and what it lost. */
export interface Projection<T> {
  output: T;
  lost: SemanticLoss[];
}

/** One file entry a role projection produces. */
export interface ProjectedFile {
  /** Appended to the destination name, for example `.mdc`. */
  suffix: string;
  content: string;
}

/** Parsed Markdown frontmatter and body. */
export interface Frontmatter {
  data: Record<string, unknown>;
  body: string;
  /** Whether the source had a frontmatter block at all. */
  present: boolean;
}

const FENCE = /^---\n([\s\S]*?)\n---[ \t]*(?:\n|$)/;

/**
 * Text with CRLF and lone CR line endings turned into LF, as the engine's
 * frontmatter reader treats them, so no line ending hides a field.
 */
export function normalizeNewlines(text: string): string {
  return text.replace(/\r\n?/g, "\n");
}

/**
 * Split Markdown into its YAML frontmatter and body (line endings normalized).
 *
 * @throws {Error} When the frontmatter is not a string-keyed mapping.
 */
export function splitFrontmatter(text: string, label: string): Frontmatter {
  // A leading byte-order mark is not content: the fence still opens the file.
  const normalized = normalizeNewlines(text).replace(/^\uFEFF/, "");
  const match = FENCE.exec(normalized);
  if (!match) {
    return { body: normalized, data: {}, present: false };
  }
  const parsed = parse(match[1]!, { uniqueKeys: true }) as unknown;
  if (parsed !== null && (typeof parsed !== "object" || Array.isArray(parsed))) {
    throw new Error(`${label}: frontmatter must be a mapping`);
  }
  return {
    body: normalized.slice(match[0].length),
    data: (parsed ?? {}) as Record<string, unknown>,
    present: true,
  };
}

/**
 * Render frontmatter and body back to Markdown, keys in the given order.
 * Entries whose value is undefined are left out.
 */
export function joinFrontmatter(entries: Array<[string, unknown]>, body: string): string {
  const lines = entries
    .filter(([, value]) => value !== undefined)
    .map(([key, value]) => `${key}: ${yamlScalar(value)}`);
  return `---\n${lines.join("\n")}\n---\n${body.startsWith("\n") ? body.slice(1) : body}`;
}

/** Plain YAML scalars that need no quoting and read back as the same string. */
const PLAIN = /^[A-Za-z0-9][A-Za-z0-9 ,.()'/_+-]*$/;

/**
 * One frontmatter value as YAML. A string is written plain only when every
 * YAML reader (1.1 and 1.2 core schemas) reads it back as that same string;
 * anything else (aliases, collections, comments, mappings, numbers such as
 * `123` or `1e3`, booleans, nulls, timestamps) is a quoted scalar.
 */
function yamlScalar(value: unknown): string {
  if (typeof value === "boolean") {
    return String(value);
  }
  const text = String(value);
  if (PLAIN.test(text) && readsBackAsString(text)) {
    return text;
  }
  // JSON strings are valid YAML flow scalars: colons, `#` and leading
  // symbols stay part of the string.
  return JSON.stringify(text);
}

/** Whether `text` written plain reads back as the same string in YAML 1.1 and 1.2. */
function readsBackAsString(text: string): boolean {
  return (["1.1", "1.2"] as const).every((version) => {
    try {
      return parse(`value: ${text}`, { version }).value === text;
    } catch {
      return false;
    }
  });
}

/**
 * A string list field (`a, b` or a YAML list), or null when absent.
 *
 * @throws {Error} When the field is neither.
 */
export function stringList(value: unknown, label: string): string[] | null {
  if (value === undefined || value === null) {
    return null;
  }
  if (typeof value === "string") {
    return splitTopLevel(value)
      .map((item) => item.trim())
      .filter((item) => item !== "");
  }
  if (Array.isArray(value) && value.every((item) => typeof item === "string")) {
    return value.map((item) => item.trim()).filter((item) => item !== "");
  }
  throw new Error(`${label} must be a string or a list of strings`);
}

/**
 * Split on commas outside braces, so a brace expansion such as
 * `src/{a,b}/**` stays one pattern.
 */
function splitTopLevel(text: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let start = 0;
  for (let at = 0; at < text.length; at += 1) {
    const char = text[at];
    if (char === "{") {
      depth += 1;
    } else if (char === "}" && depth > 0) {
      depth -= 1;
    } else if (char === "," && depth === 0) {
      parts.push(text.slice(start, at));
      start = at + 1;
    }
  }
  parts.push(text.slice(start));
  return parts;
}

/**
 * Display form of each field's value, for loss messages and receipts.
 */
export function describeInvocation(invocation: Invocation): string {
  switch (invocation) {
    case "user-only":
      return "user-only";
    case "model-only":
      return "model-only";
    case "model":
      return "model-invocable";
  }
}

function describeActivation(activation: Activation): string {
  switch (activation.kind) {
    case "always":
      return "always-on";
    case "glob":
      return `glob-scoped (${activation.globs.join(", ")})`;
    case "on-request":
      return "on-request";
  }
}

function describePermissions(permissions: string[] | null): string {
  return permissions === null ? "unrestricted" : `restricted (${permissions.join("; ")})`;
}

/**
 * Fields `delivered` changes relative to `source`, each classified as
 * widening or narrowing. Anything not provably narrower is widening.
 */
export function diffSemantics(source: Semantics, delivered: Semantics): SemanticLoss[] {
  const lost: SemanticLoss[] = [];
  if (source.invocation !== null && delivered.invocation !== source.invocation) {
    const to = delivered.invocation ?? "model";
    // Narrowing only when every delivered invoker was already allowed; a
    // new invoker (the user for a model-only workflow) is widening.
    const allowed = INVOKERS[source.invocation];
    const narrowing = [...INVOKERS[to]].every((invoker) => allowed.has(invoker));
    lost.push({
      effect: narrowing ? "narrowing" : "widening",
      field: "invocation",
      from: describeInvocation(source.invocation),
      to: describeInvocation(to),
    });
  }
  if (
    source.activation !== null &&
    delivered.activation !== null &&
    !sameActivation(source.activation, delivered.activation)
  ) {
    lost.push({
      effect: narrowerActivation(source.activation, delivered.activation)
        ? "narrowing"
        : "widening",
      field: "activation",
      from: describeActivation(source.activation),
      to: describeActivation(delivered.activation),
    });
  }
  if (!sameList(source.permissions, delivered.permissions)) {
    const narrowing =
      source.permissions === null ||
      (delivered.permissions !== null &&
        delivered.permissions.every((item) => source.permissions!.includes(item)) &&
        delivered.permissions.length > 0);
    lost.push({
      effect: narrowing ? "narrowing" : "widening",
      field: "permissions",
      from: describePermissions(source.permissions),
      to: describePermissions(delivered.permissions),
    });
  }
  return lost;
}

function sameActivation(left: Activation, right: Activation): boolean {
  if (left.kind !== right.kind) {
    return false;
  }
  if (left.kind === "glob" && right.kind === "glob") {
    return sameList(left.globs, right.globs);
  }
  return true;
}

/** Narrower: always → glob or on-request, or a subset of the source's globs. */
function narrowerActivation(source: Activation, delivered: Activation): boolean {
  if (source.kind === "always") {
    return delivered.kind !== "always";
  }
  if (source.kind === "glob" && delivered.kind === "glob") {
    return delivered.globs.every((glob) => source.globs.includes(glob));
  }
  return false;
}

function sameList(left: string[] | null, right: string[] | null): boolean {
  if (left === null || right === null) {
    return left === right;
  }
  const sorted = (items: string[]) => [...items].sort().join("\u0000");
  return sorted(left) === sorted(right);
}

/** The capability and destination a projection is judged for. */
export interface GateSubject {
  /** Package (plugin) ID. */
  owner: string;
  publisher?: string;
  role: Role;
  id: string;
  host: HostId;
  mode: Mode;
  /** Scope the consumer requested. */
  scope: Scope;
  /**
   * Scope the route really delivers to, when it differs from `scope` (a host
   * CLI that installs user-wide even for a project request).
   */
  effectiveScope?: Scope;
}

/**
 * Exact qualified capability IDs an `overrides.projection` entry may name:
 * `<publisher>/<package>:<role>/<id>`, the same grammar the engine's
 * `parse_id` accepts minus package-only and resource IDs.
 */
export const ACCEPTANCE_CAPABILITY =
  /^[a-z0-9]+(?:-[a-z0-9]+)*\/[a-z0-9]+(?:-[a-z0-9]+)*:(?:skill|instruction|specialist|workflow|lifecycle|integration)\/[a-z0-9]+(?:-[a-z0-9]+)*$/;

/**
 * Qualified capability ID: `<publisher>/<package>:<role>/<id>`, or
 * `<package>:<role>/<id>` when the publisher is unknown.
 */
export function qualifiedId(subject: Pick<GateSubject, "owner" | "publisher" | "role" | "id">) {
  const prefix =
    subject.publisher === undefined ? subject.owner : `${subject.publisher}/${subject.owner}`;
  return `${prefix}:${subject.role}/${subject.id}`;
}

/** Strict projection refused a widening loss nothing accepted. */
export class ProjectionRejectedError extends Error {
  readonly capability: string;
  readonly losses: SemanticLoss[];

  constructor(subject: GateSubject, losses: SemanticLoss[], alternatives: string[]) {
    const capability = qualifiedId(subject);
    // A repository's answers never widen delivery beyond that repository.
    const fields = [
      ...new Set(losses.filter((loss) => loss.field !== "scope").map((loss) => loss.field)),
    ];
    const options = [
      ...alternatives,
      ...(fields.length > 0 && subject.publisher !== undefined
        ? [
            `accept the loss with an overrides.projection entry (capability: ${capability}, ` +
              `field: ${fields.join(" | ")}) in the repository's ai-skills.yaml`,
          ]
        : []),
      ...(losses.some((loss) => loss.field === "scope")
        ? ["install it at user scope explicitly (--global), where the route really delivers"]
        : []),
      "exclude the capability",
    ];
    super(
      `✖ ${capability} → ${subject.host} (${subject.mode}, ${subject.scope}):\n` +
        losses
          .map((loss) => `  lost ${lossLabel(loss.field)} (${loss.from} → ${loss.to}); `)
          .join("\n") +
        "strict projection rejects.\n" +
        `  Options: ${options.join(", or ")}.`,
    );
    this.name = "ProjectionRejectedError";
    this.capability = capability;
    this.losses = losses;
  }
}

function lossLabel(field: SemanticField): string {
  switch (field) {
    case "invocation":
      return "invocation restriction";
    case "activation":
      return "activation scope";
    case "permissions":
      return "tool restriction";
    case "scope":
      return "scope";
  }
}

/** A role cell without supported evidence was asked to plan. */
export class UnsupportedCellError extends Error {
  readonly state: CellState;

  constructor(
    cell: Pick<GateSubject, "host" | "mode" | "scope" | "role">,
    state: CellState,
    reason: string,
    alternatives: string[] = [],
  ) {
    super(
      `${cell.role} → ${cell.host} (${cell.mode}, ${cell.scope}) is ${state}: ${reason}. ` +
        "Nothing was written." +
        (alternatives.length > 0 ? ` Supported instead: ${alternatives.join(", ")}.` : ""),
    );
    this.name = "UnsupportedCellError";
    this.state = state;
  }
}

/**
 * The scope loss of a route that delivers somewhere other than requested,
 * or null when it delivers where asked.
 */
export function scopeLoss(subject: Pick<GateSubject, "effectiveScope" | "scope">) {
  const effective = subject.effectiveScope ?? subject.scope;
  if (effective === subject.scope) {
    return null;
  }
  return {
    effect: effective === "user" ? "widening" : "narrowing",
    field: "scope",
    from: subject.scope,
    to: effective,
  } satisfies SemanticLoss;
}

/**
 * Judge one projection's losses.
 *
 * Projection is strict by default: every widening loss needs an
 * `overrides.projection` entry naming exactly this fully qualified
 * capability and that field; an entry for one field never covers another.
 * The requested and effective scope are always compared: a project request
 * delivered user-wide is refused outright, because a repository's answers
 * cannot consent for every other project. Narrowing losses pass and are
 * reported.
 *
 * @returns The receipt record for the projection.
 * @throws {ProjectionRejectedError} For any unaccepted widening loss.
 */
export function gateProjection(
  subject: GateSubject,
  lost: readonly SemanticLoss[],
  acceptances: readonly ProjectionAcceptance[] = [],
  alternatives: string[] = [],
): ProjectionRecord {
  const scope = scopeLoss(subject);
  const all =
    scope === null ? [...lost] : [...lost.filter((loss) => loss.field !== "scope"), scope];
  // Without a publisher there is no fully qualified ID to accept.
  const capability = subject.publisher === undefined ? null : qualifiedId(subject);
  const accepts = (field: SemanticField) =>
    field !== "scope" &&
    capability !== null &&
    acceptances.some((entry) => entry.field === field && entry.capability === capability);
  const widening = all.filter((loss) => loss.effect === "widening");
  const refused = widening.filter((loss) => !accepts(loss.field));
  if (refused.length > 0) {
    throw new ProjectionRejectedError(subject, refused, alternatives);
  }
  return {
    accepted: widening,
    capability: qualifiedId(subject),
    host: subject.host,
    id: subject.id,
    mode: subject.mode,
    narrowed: all.filter((loss) => loss.effect === "narrowing"),
    owner: subject.owner,
    role: subject.role,
    scope: subject.scope,
    state: all.length > 0 ? "partial" : "supported",
  };
}

/**
 * Fields a set of records lost, for a plan's support report.
 */
export function lostFieldNames(records: readonly ProjectionRecord[]): string[] {
  const fields = new Set(
    records.flatMap((record) => [...record.accepted, ...record.narrowed].map((loss) => loss.field)),
  );
  return [...fields].sort();
}
