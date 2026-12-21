import type { PolicySource } from "../policy/merge.ts";

export interface Surface {
  commands: string[][];
  endpoints: string[];
  events: string[];
  secrets: string[];
  /** Gated skill or agent frontmatter entries; absent for hooks and servers. */
  frontmatter?: string[];
}

export interface Grant extends Partial<Surface> {
  capability: string;
  origin: string;
  digest: string;
}

export type TrustDocument = "forbid" | { grants?: Grant[]; forbidUnpinnedLaunchers?: boolean };

export interface Trust {
  forbid: boolean;
  forbidUnpinnedLaunchers: boolean;
  grants: Grant[];
}

/** Only consumer inputs validated by loadPolicy are authoritative. */
export function loadGrants(inputs: PolicySource[]): Trust {
  const trust: Trust = { forbid: false, forbidUnpinnedLaunchers: false, grants: [] };
  for (const { document } of inputs) {
    const rule = document.trust;
    if (rule === "forbid") {
      trust.forbid = true;
    } else if (rule) {
      trust.forbidUnpinnedLaunchers ||= rule.forbidUnpinnedLaunchers === true;
      trust.grants.push(...(rule.grants ?? []));
    }
  }
  return trust;
}

/** Preserve argv order and grant boundaries while ignoring set and key order. */
export function trustFingerprint(trust: Trust): unknown {
  return {
    ...trust,
    grants: trust.grants
      .map((grant) =>
        JSON.stringify([
          grant.capability,
          grant.origin,
          grant.digest,
          (grant.commands ?? []).map((argv) => JSON.stringify(argv)).sort(),
          [...(grant.endpoints ?? [])].sort(),
          [...(grant.events ?? [])].sort(),
          [...(grant.secrets ?? [])].sort(),
          [...(grant.frontmatter ?? [])].sort(),
        ]),
      )
      .sort(),
  };
}
