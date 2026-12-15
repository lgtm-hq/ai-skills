import { projectorFor } from "../modes/plan.ts";
import type { Projector } from "../modes/plan.ts";
import { HOST_DEFINITIONS, defaultHostMode, nativeRoute } from "./hosts.ts";

const NATIVE: Projector = "native";
const EXPLODE: Projector = "explode";

/**
 * Hosts that can receive a native plugin (tree drop or CLI).
 */
export const NATIVE_PROJECTOR_AGENTS: ReadonlySet<string> = new Set(
  HOST_DEFINITIONS.filter((host) => host.native !== null).map((host) => host.id),
);

/**
 * Default projector when doctor has no cache yet (issue #376).
 *
 * Read from each host definition's default delivery mode. Install consults
 * ``sk doctor``'s host cache before this default.
 */
export const DEFAULT_PROJECTOR_BY_AGENT: Readonly<Record<string, Projector>> = Object.fromEntries(
  HOST_DEFINITIONS.map((host) => [host.id, projectorFor(host.defaultMode)]),
);

/**
 * Resolve the projector for one agent.
 *
 * Vendor installs are always exploded: native delivery is first-party only.
 *
 * @throws {Error} When `--projector native` is combined with `--vendor`.
 */
export function resolveProjector(
  agent: string,
  override?: Projector | null,
  options: { vendor?: boolean } = {},
): Projector {
  if (options.vendor) {
    if (override === NATIVE) {
      throw new Error("--mode native-plugin is first-party only; omit --vendor or use a file mode");
    }
    return EXPLODE;
  }
  if (override === NATIVE || override === EXPLODE) {
    return override;
  }
  return projectorFor(defaultHostMode(agent));
}

/**
 * Reject native delivery on hosts that cannot load plugins.
 *
 * @throws {Error} When native is requested for an explode-only host.
 */
export function assertProjectorSupported(agent: string, projector: Projector): void {
  if (projector !== NATIVE || nativeRoute(agent) !== null) {
    return;
  }
  throw new Error(
    `Native plugin delivery is not supported for agent "${agent}". Use --mode user-explode ` +
      "(user scope) or --mode repo-materialize (project scope).",
  );
}
