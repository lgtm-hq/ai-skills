import { modeScopeGate } from "../modes/plan.ts";
import { nativeScopeEvidence, nativeScopeRejection, nativeScopeSupport } from "./hosts.ts";
import type { AdapterId, Deviation, Mode, SupportReport, SupportRequest } from "./types.ts";

/**
 * Build a support report. The state stays `unverified` unless recorded
 * evidence says otherwise; adapters never upgrade a parity cell here.
 */
export function supportReport(
  adapter: AdapterId,
  request: SupportRequest,
  details: Partial<Pick<SupportReport, "route" | "state" | "lostFields" | "reason">> & {
    deviations?: Deviation[];
  } = {},
): SupportReport {
  const route = details.route ?? "available";
  return {
    adapter,
    host: request.host,
    role: request.role,
    mode: request.mode,
    scope: request.scope,
    route,
    state: details.state ?? (route === "available" ? "unverified" : "adapter-missing"),
    lostFields: details.lostFields ?? [],
    deviations: details.deviations ?? [],
    reason:
      details.reason ??
      (route === "available"
        ? "no current parity evidence is wired into this adapter yet (#585)"
        : null),
  };
}

/**
 * Support details refusing a native request at a scope the host route
 * cannot serve (#584), or null when the scope is supported. The reason names
 * the host, the scope, the evidence and the mode to use instead.
 */
export function nativeScopeGate(
  request: SupportRequest,
): Pick<SupportReport, "route" | "state" | "reason"> | null {
  if (request.mode !== "native-plugin") {
    return null;
  }
  const support = nativeScopeSupport(request.host, request.scope);
  const reason = nativeScopeRejection(request.host, request.scope);
  if (!support || support.supported || !reason) {
    return null;
  }
  return { reason, route: "unavailable", state: support.state };
}

/**
 * A native support report with the route's scope table and evidence.
 */
export function withScopes(report: SupportReport): SupportReport {
  return { ...report, scopes: nativeScopeEvidence(report.host) };
}

/**
 * Refuse a request outside the adapter's hosts, modes or roles, a mode and
 * scope that do not go together, or a request without a local source.
 */
export function routeGate(
  request: SupportRequest,
  expected: { modes: readonly Mode[]; hosts: readonly string[]; roles?: readonly string[] },
): string | null {
  if (!expected.hosts.includes(request.host)) {
    return `host ${request.host} is not served by this adapter`;
  }
  if (!expected.modes.includes(request.mode)) {
    return `this adapter delivers ${expected.modes.join(" or ")}, not ${request.mode}`;
  }
  const scope = modeScopeGate(request.mode, request.scope);
  if (scope) {
    return scope;
  }
  if (!(expected.roles ?? ["skill"]).includes(request.role)) {
    return `role ${request.role} has no projection in this adapter`;
  }
  if (!request.localSource) {
    return (
      "no locally rendered, filtered artifact is available; managed installs never " +
      "fetch a remote source or hand off to the skills CLI"
    );
  }
  return null;
}
