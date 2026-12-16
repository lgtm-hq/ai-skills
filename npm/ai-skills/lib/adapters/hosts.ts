import { CLAUDE_CODE_HOST } from "./claude-code/host.ts";
import { CODEX_HOST } from "./codex/host.ts";
import { COPILOT_HOST } from "./copilot/host.ts";
import { CURSOR_HOST } from "./cursor/host.ts";
import { SCOPES } from "./types.ts";
import type {
  HostDefinition,
  Mode,
  NativeRoute,
  NativeScopeSupport,
  Scope,
  ScopeEvidence,
  StateScope,
} from "./types.ts";
import { join, posix } from "node:path";

/**
 * Host table, in interactive display order.
 *
 * This is the only place host IDs, skill directories, CLI binaries and labels
 * are enumerated; core modules read them through the helpers below. The module
 * is a leaf (no gateway imports) so `lockfile.ts` can use it without a cycle.
 */
export const HOST_DEFINITIONS: readonly HostDefinition[] = Object.freeze([
  CLAUDE_CODE_HOST,
  CURSOR_HOST,
  CODEX_HOST,
  COPILOT_HOST,
]);

const BY_ID: ReadonlyMap<string, HostDefinition> = new Map(
  HOST_DEFINITIONS.map((host) => [host.id, host]),
);

/**
 * Known host IDs in display order.
 */
export function hostIds(): string[] {
  return HOST_DEFINITIONS.map((host) => host.id);
}

/**
 * Whether `id` names a registered host.
 */
export function isKnownHost(id: unknown): id is string {
  return typeof id === "string" && BY_ID.has(id);
}

/**
 * Host definition, or undefined for an unknown ID.
 */
export function findHost(id: string): HostDefinition | undefined {
  return BY_ID.get(id);
}

/**
 * Exploded skills directory per host, relative to the scope base.
 */
export function hostSkillPaths(): Record<string, string> {
  return Object.fromEntries(HOST_DEFINITIONS.map((host) => [host.id, host.skillDir]));
}

/**
 * Native route for a host, or null when the host is explode-only or unknown.
 */
export function nativeRoute(id: string): NativeRoute | null {
  return BY_ID.get(id)?.native ?? null;
}

/**
 * Evidence-backed native support for one scope, or null for a host without
 * a native route.
 */
export function nativeScopeSupport(id: string, scope: Scope): NativeScopeSupport | null {
  return nativeRoute(id)?.scopes[scope] ?? null;
}

/**
 * Every scope of a host's native route with its support and evidence, for
 * support reports.
 */
export function nativeScopeEvidence(id: string): ScopeEvidence[] {
  const route = nativeRoute(id);
  if (!route) {
    return [];
  }
  return SCOPES.map((scope) => ({
    evidence: route.scopes[scope].evidence,
    scope,
    supported: route.scopes[scope].supported,
  }));
}

/**
 * Why a host's native route cannot serve `scope`, naming the host, the scope
 * and the mode to use instead; null when the scope is supported or the host
 * has no native route.
 */
export function nativeScopeRejection(id: string, scope: Scope): string | null {
  const support = nativeScopeSupport(id, scope);
  if (!support || support.supported) {
    return null;
  }
  return (
    `${id} native-plugin cannot deliver to ${scope} scope: ${support.reason} ` +
    `(${citation(support.evidence)}); use --mode ${support.alternative} at ${scope} scope`
  );
}

/**
 * One evidence path, or the shared directory and count of several.
 */
function citation(evidence: readonly string[]): string {
  const [first, ...rest] = evidence;
  if (!first || rest.length === 0) {
    return first ?? "no recorded evidence";
  }
  const dir = posix.dirname(first);
  return evidence.every((path) => posix.dirname(path) === dir)
    ? `${dir}/, ${evidence.length} records`
    : evidence.join(", ");
}

/**
 * Refuse native delivery at a scope the host route does not support.
 *
 * @throws {Error} Naming the host, the scope and the alternative mode.
 */
export function assertNativeScope(id: string, scope: Scope): void {
  const rejection = nativeScopeRejection(id, scope);
  if (rejection) {
    throw new Error(rejection);
  }
}

/**
 * Host scope a CLI-native install record registered at. Records written
 * before #584 carry none: their host CLI always installed user-wide.
 */
export function recordedHostScope(install: { hostScope?: Scope }): Scope {
  return install.hostScope ?? "user";
}

/**
 * Marketplace a CLI-native record installed from. Records written before
 * #584 carry none: they always used the shared `ai-skills` name.
 */
export function recordedMarketplace(install: { marketplace?: string }): string {
  return install.marketplace ?? "ai-skills";
}

/**
 * Hosts that can receive a native plugin, sorted.
 */
export function nativeHostIds(): string[] {
  return HOST_DEFINITIONS.filter((host) => host.native !== null)
    .map((host) => host.id)
    .sort();
}

/**
 * Delivery mode a host uses when neither the lock, the profile nor doctor decides.
 */
export function defaultHostMode(id: string): Mode {
  return BY_ID.get(id)?.defaultMode ?? "user-explode";
}

/**
 * Hosts whose native route drops a local plugin tree.
 */
export function treeHostIds(): string[] {
  return HOST_DEFINITIONS.filter((host) => host.native?.kind === "tree").map((host) => host.id);
}

/**
 * Local plugin-tree root for a tree host, or null for other hosts.
 */
export function hostPluginsRoot(
  id: string,
  environment: { cwd: string; home: string; scope: Scope | StateScope },
): string | null {
  const route = nativeRoute(id);
  if (route?.kind !== "tree") {
    return null;
  }
  const base = environment.scope === "project" ? environment.cwd : environment.home;
  return join(base, route.pluginsDir);
}
