import { assertNativeScope, nativeRoute, nativeScopeRejection } from "../adapters/hosts.ts";
import { ADAPTERS } from "../adapters/index.ts";
import type { Mode, PolicyMarkers, Scope } from "../adapters/types.ts";
import { fileModeFor } from "../modes/plan.ts";
import type { Projector } from "../modes/plan.ts";
import type { Policy } from "./merge.ts";
import { allowsOrigin, evaluateTrust } from "../trust/evaluate.ts";
import type { Decision } from "../trust/evaluate.ts";
import schema from "../../data/schema/policy.v1.schema.json" with { type: "json" };

export function detectPolicyMarkers(
  host: string,
  env: Record<string, string | undefined> = process.env,
): PolicyMarkers {
  const adapter = ADAPTERS.forHost(host, "native-plugin");
  return (
    adapter?.detectPolicyMarkers?.(env) ?? { names: [], removes: [], source: "none", version: "1" }
  );
}

/** A probe is an upper bound. Markers can remove modes only. */
export function candidateModes(
  policy: Policy,
  host: string,
  scope: Scope,
  capability: Projector,
  markers: PolicyMarkers,
): Mode[] {
  const candidates: Mode[] = [fileModeFor(scope)];
  // Native is a candidate only at a scope the host evidence supports (#584).
  if (capability === "native" && nativeRoute(host) && !nativeScopeRejection(host, scope)) {
    candidates.unshift("native-plugin");
  }
  return candidates.filter(
    (mode) => (policy.modes.get(host)?.includes(mode) ?? true) && !markers.removes.includes(mode),
  );
}

export function requireMode(
  policy: Policy,
  host: string,
  scope: Scope,
  capability: Projector,
  markers: PolicyMarkers,
  requested?: Mode,
): Mode {
  if (requested === "native-plugin") {
    // Names the host, the scope and the alternative before any policy verdict.
    assertNativeScope(host, scope);
  }
  const candidates = candidateModes(policy, host, scope, capability, markers);
  const mode = requested ?? candidates[0];
  if (mode && candidates.includes(mode)) return mode;
  const reasons = [...(policy.modeSources.get(host) ?? []), ...markers.names];
  throw new Error(
    `policy-blocked: ${host} ${requested ?? "has no allowed mode"} (${scope}), capability=${capability}, policy=${reasons.join(", ") || "none"}`,
  );
}

export function requireTransport(policy: Policy, transport: string): void {
  if (!schema.$defs.transports.properties.allow.items.enum.includes(transport)) {
    throw new Error(`unclassified artifact transport: ${transport}`);
  }
  if (policy.network === "none" && transport !== "file") {
    throw new Error(`policy-blocked: network none forbids transport ${transport}`);
  }
  if (policy.transports && !policy.transports.some((kind) => kind === transport)) {
    throw new Error(`policy-blocked: transport ${transport} by ${policy.sources.join(", ")}`);
  }
}

/**
 * Refuse capabilities whose role the merged policy does not allow (the
 * instructions, specialists and workflows delivered beside a package's
 * skills), before anything is planned.
 */
export function checkRoles(policy: Policy, roles: Iterable<string>): void {
  if (!policy.roles) {
    return;
  }
  const blocked = [...new Set(roles)].filter(
    (role) => !(policy.roles as readonly string[]).includes(role),
  );
  if (blocked.length > 0) {
    throw new Error(
      `policy-blocked: role ${blocked.sort().join(", ")} by ${policy.sources.join(", ")}`,
    );
  }
}

/** The legacy catalog has no signed package tar to authenticate. */
export function requireUnsignedCatalogAllowed(policy: Policy): void {
  if (policy.attestation.required) {
    throw new Error("policy requires an attestation; missing bundle in legacy catalog");
  }
}

/**
 * The legacy catalog's lineage and origin rules, always applied, plus the
 * allowed roles for the roles this delivery actually requests (`skill` for
 * a catalog package's skills, by default).
 */
export function checkCatalogPackage(
  policy: Policy,
  repo: string,
  roles: Iterable<string> = ["skill"],
): void {
  if (policy.strict) {
    throw new Error(
      `policy-blocked: missing lineage in the legacy catalog, use verified artifacts (${policy.sources.join(", ")})`,
    );
  }
  const origin = repo.split("/").length === 2 ? "github.com/" + repo : repo;
  const requested = [...roles];
  checkRoles(policy, requested);
  if (requested.some((role) => role === "integration" || role === "lifecycle")) {
    throw new Error("policy-blocked: missing execution surface in legacy catalog");
  }
  if (!allowsOrigin(policy, origin)) {
    throw new Error(`policy-blocked: origin ${origin} by ${policy.sources.join(", ")}`);
  }
}

/** Plan executable approvals before composing any adapter operations. */
export function planExecutables(policy: Policy, index: unknown): Decision[] {
  requireTransport(policy, "file");
  return evaluateTrust(index, policy);
}
