import { Ajv2020 } from "ajv/dist/2020.js";
import schema from "../../data/schema/artifact-index.v1.schema.json" with { type: "json" };
import lineage from "../../data/schema/lineage.v1.schema.json" with { type: "json" };
import type { Policy } from "../policy/merge.ts";
import { classifyLaunchers } from "./launchers.ts";
import type { Grant, Surface } from "./grants.ts";

type Role = "skill" | "workflow" | "instruction" | "specialist" | "lifecycle" | "integration";

interface Executable {
  id: string;
  role: Role;
  treeDigest: string;
  origin: string;
  lineage: { lineage: { origin: string }[] }[];
  execSurface: Surface & { launchers: { tool: string; pinned: boolean }[] };
}

interface Index {
  packages: {
    capabilities: (Executable | { role: Role; execSurface?: undefined })[];
  }[];
}

const validate = new Ajv2020({ ownProperties: true, strictRequired: false, strictTuples: false })
  .addSchema(lineage)
  .compile<Index>(schema);

type Reason =
  | "trust-missing"
  | "trust-origin-changed"
  | "trust-digest-changed"
  | "trust-new-surface"
  | "trust-forbidden"
  | "unpinned-launcher"
  | "invalid-surface";

export type Decision =
  | { id: string; state: "granted" }
  | { id: string; state: "policy-blocked"; reason: Reason; grant?: Grant; delta?: Surface };

function additions(surface: Surface, previous?: Grant): Surface {
  // A JSON array encodes argv boundaries and preserves empty arguments and shell text.
  const allowed = new Set(previous?.commands?.map((argv) => JSON.stringify(argv)));
  return {
    commands: surface.commands.filter((argv) => !allowed.has(JSON.stringify(argv))),
    endpoints: surface.endpoints.filter((item) => !previous?.endpoints?.includes(item)),
    events: surface.events.filter((item) => !previous?.events?.includes(item)),
    secrets: surface.secrets.filter((item) => !previous?.secrets?.includes(item)),
    ...(surface.frontmatter && {
      frontmatter: surface.frontmatter.filter((item) => !previous?.frontmatter?.includes(item)),
    }),
  };
}

function size(delta: Surface): number {
  return (
    delta.commands.length +
    delta.endpoints.length +
    delta.events.length +
    delta.secrets.length +
    (delta.frontmatter?.length ?? 0)
  );
}

function evaluate(record: Executable, policy: Policy): Decision {
  const { id, origin, role, treeDigest: digest, execSurface } = record;
  const blocked = { id, state: "policy-blocked" } as const;
  const { launchers: claimed, ...surface } = execSurface;
  const launchers = classifyLaunchers(surface.commands);
  const origins = record.lineage.flatMap((chain) => chain.lineage.map((hop) => hop.origin));
  if (
    origin !== origins[0] ||
    !id.includes(`:${role}/`) ||
    (!surface.commands.length && !surface.endpoints.length && !surface.frontmatter?.length) ||
    // Hooks and servers never carry frontmatter; gated skills and agents always do.
    (role === "integration" || role === "lifecycle") === Boolean(surface.frontmatter?.length) ||
    (role === "lifecycle" && !surface.events.length) ||
    claimed.length !== launchers.length ||
    launchers.some(
      ({ tool, pinned }, i) => claimed[i]?.tool !== tool || claimed[i]?.pinned !== pinned,
    )
  )
    return { ...blocked, reason: "invalid-surface" };

  if (
    policy.trust.forbid ||
    (policy.roles && !policy.roles.includes(role)) ||
    origins.some((value) => !allowsOrigin(policy, value))
  ) {
    return { ...blocked, reason: "trust-forbidden" };
  }
  if (policy.trust.forbidUnpinnedLaunchers && launchers.some(({ pinned }) => !pinned)) {
    return { ...blocked, reason: "unpinned-launcher" };
  }
  const grant = { capability: id, origin, digest, ...surface };
  const named = policy.trust.grants.filter((item) => item.capability === id);
  const local = named.filter((item) => item.origin === origin);
  const exact = local.filter((item) => item.digest === digest);
  // One approval must cover every entry. Never union independent approvals.
  const candidates = exact.length ? exact : local.length ? local : named;
  const delta =
    candidates
      .map((item) => additions(surface, item))
      .sort((left, right) => size(left) - size(right))[0] ?? additions(surface);
  if (exact.length && !size(delta)) return { id, state: "granted" };
  const reason = !named.length
    ? "trust-missing"
    : !local.length
      ? "trust-origin-changed"
      : !exact.length
        ? "trust-digest-changed"
        : "trust-new-surface";
  return { ...blocked, reason, grant, delta };
}

export function allowsOrigin(policy: Policy, origin: string): boolean {
  const matches = (rule: string) =>
    rule.endsWith("*") ? origin.startsWith(rule.slice(0, -1)) : origin === rule;
  return (
    !policy.vendorDenies.some(matches) && policy.vendorAllows.every((list) => list.some(matches))
  );
}

/** The planner accepts complete v1 metadata only. Missing surfaces stop the whole plan. */
export function evaluateTrust(index: unknown, policy: Policy): Decision[] {
  if (!validate(index)) throw new Error("policy-blocked: unknown or malformed artifact metadata");
  const decisions: Decision[] = [];
  for (const pkg of index.packages) {
    for (const item of pkg.capabilities) {
      // Skills and agents with executable frontmatter carry an execSurface too (#762).
      if (item.role === "integration" || item.role === "lifecycle" || item.execSurface)
        decisions.push(evaluate(item as Executable, policy));
    }
  }
  return decisions;
}
