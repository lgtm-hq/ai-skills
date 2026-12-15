/**
 * Host role cells: where each projected role lands per host, mode and scope,
 * and the recorded parity state that decides whether it may be planned.
 *
 * Adapters supply one `HostRoles` table per host (`lib/adapters/<host>/roles.ts`).
 * Only cells host evidence marks `supported` carry a target; every other
 * cell names its state and reason and is rejected before planning.
 */
import { MODES } from "../adapters/types.ts";
import type {
  CellState,
  HostId,
  KeptItem,
  Mode,
  ProjectionAcceptance,
  ProjectionRecord,
  Scope,
} from "../adapters/types.ts";
import type { InstructionFormat } from "./instruction.ts";
import { parseInstruction, projectInstruction } from "./instruction.ts";
import type { Projection, ProjectedFile } from "./semantics.ts";
import { gateProjection, UnsupportedCellError } from "./semantics.ts";
import type { SpecialistFormat } from "./specialist.ts";
import { parseSpecialist, projectSpecialist } from "./specialist.ts";
import type { WorkflowFormat } from "./workflow.ts";
import { parseWorkflow, projectWorkflow } from "./workflow.ts";

/** Roles delivered through role projections. */
export const PROJECTED_ROLES = ["instruction", "specialist", "workflow"] as const;

/** A role delivered through a role projection. */
export type ProjectedRole = (typeof PROJECTED_ROLES)[number];

/** Host format of a projected role. */
export type RoleFormat = InstructionFormat | SpecialistFormat | WorkflowFormat;

/** Where a supported cell writes. */
export type RoleTarget =
  /**
   * One file per capability under `dir`: relative to the scope base in file
   * modes, or to the plugin root inside a native envelope.
   */
  | { kind: "directory"; dir: string; format: RoleFormat }
  /** One managed marker block per package in a shared file (opt-in). */
  | { kind: "marker-block"; file: string; format: "agents-md" };

/** One role × mode × scope cell for a host. */
export interface RoleCell {
  state: CellState;
  /** Why the cell has this state (evidence or its absence). */
  reason: string;
  /** Evidence records, relative to the repository root. */
  evidence: string[];
  /** Set exactly when `state` is `supported`. */
  target?: RoleTarget;
}

/** Cell key: `<mode>/<scope>`. */
export type CellKey = `${Mode}/${Scope}`;

/** A host's role cells and host-only field rules. */
export interface HostRoles {
  host: HostId;
  /**
   * Whether the host enforces a skill's `disable-model-invocation`
   * (`src/ai_skills_engine/data/host_attributes.yaml`).
   */
  skillInvocation: "preserve" | "unverified";
  /** Recorded cells; any other pair is `fallback`. */
  cells: Partial<Record<ProjectedRole, Partial<Record<CellKey, RoleCell>>>>;
  /** State and reason for cells the table does not list. */
  fallback: Pick<RoleCell, "state" | "reason">;
  /**
   * Refuse a supported cell when the consumer's environment moves the host
   * away from the location the evidence measured (for example a configured
   * host home the gateway does not resolve).
   *
   * @throws {Error} Naming the unsupported configuration.
   */
  assertEnvironment?(
    cell: { mode: Mode; scope: Scope },
    env: { home: string; vars?: Readonly<Record<string, string | undefined>> },
  ): void;
}

/**
 * Whether `role` is delivered through a role projection.
 */
export function isProjectedRole(role: string): role is ProjectedRole {
  return (PROJECTED_ROLES as readonly string[]).includes(role);
}

/**
 * The cell for one role, mode and scope.
 */
export function roleCell(
  roles: HostRoles,
  role: ProjectedRole,
  mode: Mode,
  scope: Scope,
): RoleCell {
  const cell = roles.cells[role]?.[`${mode}/${scope}`];
  if (cell) {
    return cell;
  }
  return { ...roles.fallback, evidence: [] };
}

/**
 * Supported cells of the same role on the same host, for rejection messages.
 */
export function supportedAlternatives(
  roles: HostRoles,
  role: ProjectedRole,
  except: { mode: Mode; scope: Scope },
): string[] {
  const alternatives: string[] = [];
  for (const mode of MODES) {
    for (const scope of ["user", "project"] as const) {
      if (mode === except.mode && scope === except.scope) {
        continue;
      }
      const cell = roleCell(roles, role, mode, scope);
      if (cell.state === "supported" && cell.target) {
        const where = cell.target.kind === "directory" ? cell.target.dir : cell.target.file;
        alternatives.push(`--mode ${mode} --scope ${scope} (${where}, verified)`);
      }
    }
  }
  return alternatives;
}

/**
 * The cell's target, or an error naming its parity state.
 *
 * @throws {UnsupportedCellError} When the cell is not `supported`.
 */
export function requireSupportedCell(
  roles: HostRoles,
  role: ProjectedRole,
  mode: Mode,
  scope: Scope,
): RoleTarget {
  const cell = roleCell(roles, role, mode, scope);
  if (cell.state !== "supported" || !cell.target) {
    throw new UnsupportedCellError(
      { host: roles.host, mode, role, scope },
      cell.state,
      cell.reason,
      supportedAlternatives(roles, role, { mode, scope }),
    );
  }
  return cell.target;
}

/** Dialect a role's source is read in when the artifact names none. */
export function defaultDialect(role: ProjectedRole): string {
  switch (role) {
    case "instruction":
      return "markdown-instruction";
    case "specialist":
      return "claude-code-agent";
    case "workflow":
      return "claude-code-command";
  }
}

/**
 * Convert one capability's source text to a host format (pure).
 *
 * @throws {Error} When the dialect has no projection or the format does not
 *   belong to the role.
 */
export function projectRole(
  role: ProjectedRole,
  text: string,
  dialect: string,
  format: RoleFormat,
  name: string,
  label: string,
): Projection<ProjectedFile> {
  switch (role) {
    case "instruction":
      if (format !== "cursor-rule" && format !== "agents-md") {
        break;
      }
      return projectInstruction(parseInstruction(text, dialect, label), format);
    case "specialist":
      if (format !== "cursor-agent") {
        break;
      }
      return projectSpecialist(parseSpecialist(text, dialect, label), format, name);
    case "workflow":
      if (format !== "cursor-command") {
        break;
      }
      return projectWorkflow(parseWorkflow(text, dialect, label), format);
  }
  throw new Error(`${label}: format ${format} does not deliver role ${role}`);
}

/** What `renderCapability` needs about the destination. */
export interface RenderTarget {
  roles: HostRoles;
  mode: Mode;
  scope: Scope;
  owner: string;
  publisher?: string;
  acceptances: readonly ProjectionAcceptance[];
  /** Scope the route really delivers to, when it differs from `scope`. */
  effectiveScope?: Scope;
}

/**
 * Convert and judge one kept capability for a supported cell.
 *
 * @returns The bytes to write, the destination suffix and the receipt record.
 * @throws {UnsupportedCellError} When the cell is not supported.
 * @throws {ProjectionRejectedError} When a widening loss is not accepted.
 */
export function renderCapability(
  item: KeptItem,
  source: Uint8Array,
  target: RenderTarget,
): { suffix: string; content: Uint8Array; record: ProjectionRecord } {
  if (!isProjectedRole(item.role)) {
    throw new Error(`${item.id}: role ${item.role} has no role projection`);
  }
  const role = item.role;
  const cell = requireSupportedCell(target.roles, role, target.mode, target.scope);
  const projection = projectRole(
    role,
    new TextDecoder("utf-8", { fatal: true }).decode(source),
    item.dialect ?? defaultDialect(role),
    cell.format,
    item.name,
    `${item.id} (${item.source})`,
  );
  const record = gateProjection(
    {
      host: target.roles.host,
      id: item.id,
      mode: target.mode,
      owner: target.owner,
      role,
      scope: target.scope,
      ...(target.effectiveScope === undefined ? {} : { effectiveScope: target.effectiveScope }),
      ...(target.publisher === undefined ? {} : { publisher: target.publisher }),
    },
    projection.lost,
    target.acceptances,
    supportedAlternatives(target.roles, role, { mode: target.mode, scope: target.scope }),
  );
  return {
    content: new TextEncoder().encode(projection.output.content),
    record,
    suffix: projection.output.suffix,
  };
}
