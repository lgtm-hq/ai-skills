/**
 * The delivery axis of every plan: mode × scope (ADR 0010, #581).
 *
 * This module knows modes and scopes only. It holds no host or role names:
 * adapters bring those, and the file modes consume per-role projections
 * (`./files.ts`) without knowing which role they deliver.
 */
import { MODES, SCOPES } from "../adapters/types.ts";
import type { Mode, Scope, StateScope } from "../adapters/types.ts";

/** Legacy projector vocabulary still persisted in plugin records. */
export type Projector = "native" | "explode";

/** Scopes each mode can deliver to. Adapters narrow this further per host. */
const MODE_SCOPES: Readonly<Record<Mode, readonly Scope[]>> = Object.freeze({
  "native-plugin": ["user", "project"],
  "user-explode": ["user"],
  "repo-materialize": ["project"],
});

/**
 * Whether `value` is a delivery mode.
 */
export function isMode(value: unknown): value is Mode {
  return typeof value === "string" && (MODES as readonly string[]).includes(value);
}

/**
 * Whether `value` is an install scope.
 */
export function isScope(value: unknown): value is Scope {
  return typeof value === "string" && (SCOPES as readonly string[]).includes(value);
}

/**
 * Why a mode cannot deliver to a scope, or null when the pair is valid.
 *
 * The mode never changes the scope it was asked for: an invalid pair is
 * rejected, not rerouted.
 */
export function modeScopeGate(mode: Mode, scope: Scope): string | null {
  if (MODE_SCOPES[mode].includes(scope)) {
    return null;
  }
  if (mode === "user-explode") {
    return "user-explode writes the host's user directories; project scope uses repo-materialize";
  }
  if (mode === "repo-materialize") {
    return "repo-materialize writes into a repository; user scope uses user-explode";
  }
  return `${mode} does not deliver to ${scope} scope`;
}

/**
 * Whether a mode writes plain files (as opposed to a plugin route).
 */
export function isFileMode(mode: Mode): boolean {
  return mode === "user-explode" || mode === "repo-materialize";
}

/**
 * The file mode that serves a scope: user directories or the repository.
 */
export function fileModeFor(scope: Scope): Mode {
  return scope === "project" ? "repo-materialize" : "user-explode";
}

/**
 * Delivery mode for a legacy projector at a scope.
 *
 * Project-scope `explode` becomes (excluded) `repo-materialize`.
 */
export function modeFromProjector(projector: Projector, scope: Scope): Mode {
  return projector === "native" ? "native-plugin" : fileModeFor(scope);
}

/**
 * Legacy projector a mode is recorded under in plugin records.
 */
export function projectorFor(mode: Mode): Projector {
  return mode === "native-plugin" ? "native" : "explode";
}

/**
 * Install scope for a persisted state scope.
 */
export function scopeFromState(scope: StateScope): Scope {
  return scope === "global" ? "user" : "project";
}

/**
 * Persisted state scope (receipt directory and legacy lock) for a scope.
 */
export function stateScopeFor(scope: Scope): StateScope {
  return scope === "user" ? "global" : "project";
}

/** Delivery flags as the command line gave them. */
export interface DeliveryFlags {
  mode: Mode | null;
  scope: Scope | null;
  projector: Projector | null;
  global: boolean;
  project: boolean;
}

/**
 * Resolve `--mode/--scope` against their deprecated spellings.
 *
 * `--projector native|explode` maps to `native-plugin` or the scope's file
 * mode, and `--global/--project` to `--scope user|project`; each prints a
 * deprecation notice. The legacy fields are kept in step so code that still
 * reads them sees the same answer.
 *
 * @returns The resolved flags plus deprecation notices to print.
 * @throws {Error} When the new and old spellings disagree.
 */
export function resolveDeliveryFlags(flags: DeliveryFlags): {
  flags: DeliveryFlags;
  notices: string[];
} {
  const notices: string[] = [];
  if (flags.global && flags.project) {
    throw new Error("Choose only one scope: --global or --project");
  }
  let scope = flags.scope;
  const legacyScope: Scope | null = flags.global ? "user" : flags.project ? "project" : null;
  if (legacyScope !== null) {
    notices.push(
      `${flags.global ? "--global" : "--project"} is deprecated; use --scope ${legacyScope}`,
    );
    if (scope !== null && scope !== legacyScope) {
      throw new Error(
        `--scope ${scope} contradicts ${flags.global ? "--global" : "--project"}; pass only --scope`,
      );
    }
    scope = legacyScope;
  }
  let mode = flags.mode;
  if (flags.projector !== null) {
    const mapped = flags.projector === "native" ? "native-plugin" : null;
    notices.push(
      `--projector ${flags.projector} is deprecated; use --mode ` +
        (mapped ?? "user-explode (user scope) or --mode repo-materialize (project scope)"),
    );
    if (mode !== null && projectorFor(mode) !== flags.projector) {
      throw new Error(
        `--mode ${mode} contradicts --projector ${flags.projector}; pass only --mode`,
      );
    }
    if (mode === null && (flags.projector === "native" || scope !== null)) {
      // `explode` without a scope stays a projector until the scope is chosen.
      mode = flags.projector === "native" ? "native-plugin" : fileModeFor(scope!);
    }
  }
  if (mode !== null && scope !== null) {
    const reason = modeScopeGate(mode, scope);
    if (reason) {
      throw new Error(`--mode ${mode} --scope ${scope} is not a valid delivery: ${reason}`);
    }
  }
  return {
    flags: {
      global: scope === "user",
      mode,
      project: scope === "project",
      projector: mode === null ? flags.projector : projectorFor(mode),
      scope,
    },
    notices,
  };
}

/**
 * Receipt alias key for one capability's destination on one host.
 *
 * Each part is URI-encoded, so a package ID or capability ID containing `/`
 * cannot shift the owner boundary (see `aliasOwner`).
 */
export function aliasKey(owner: string, host: string, role: string, id: string): string {
  return [owner, host, role, id].map(encodeURIComponent).join("/");
}

/**
 * Package ID that owns an alias key.
 */
export function aliasOwner(key: string): string {
  return decodeURIComponent(key.split("/")[0]!);
}

/**
 * Whether a persisted collision answer names this capability: its bare ID,
 * or its qualified `<publisher>/<package>:<role>/<id>` form.
 */
export function collisionTargets(
  capability: string,
  target: { publisher?: string; owner: string; role: string; id: string },
): boolean {
  if (capability === target.id) {
    return true;
  }
  const suffix = `/${target.owner}:${target.role}/${target.id}`;
  return target.publisher === undefined
    ? capability.endsWith(suffix) && !capability.slice(0, -suffix.length).includes("/")
    : capability === `${target.publisher}${suffix}`;
}
