import { modeScopeGate } from "../modes/plan.ts";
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
