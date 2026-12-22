import { loadGrants, trustFingerprint } from "../trust/grants.ts";
import type { Trust } from "../trust/grants.ts";
import { sha256 } from "../adapters/fs.ts";
import type { Mode, Role } from "../adapters/types.ts";
import type { AttestationRule, PolicyDocument, Transport } from "./schema.ts";

export interface PolicySource {
  path: string;
  document: PolicyDocument;
}

export interface Policy {
  configRules?: unknown[];
  trust: Trust;
  sources: string[];
  modes: Map<string, Mode[]>;
  modeSources: Map<string, string[]>;
  roles?: Role[];
  transports?: Transport[];
  // A locator must match at least one selector in EACH list (prefixes can overlap).
  vendorAllows: string[][];
  vendorDenies: string[];
  network: NonNullable<PolicyDocument["network"]>;
  strict: boolean;
  attestation: { required: boolean; rules: AttestationRule[] };
  fingerprint: string | null;
}

function intersect<T extends string>(left: T[] | undefined, right: T[]): T[] {
  return [...new Set(right.filter((item) => !left || left.includes(item)))].sort();
}

/** Neither source order nor an empty allow-list can erase a restriction. */
export function mergePolicy(inputs: PolicySource[]): Policy {
  const policy: Policy = {
    trust: loadGrants(inputs),
    modes: new Map(),
    modeSources: new Map(),
    sources: inputs.map(({ path }) => path),
    vendorAllows: [],
    vendorDenies: [],
    network: "any",
    strict: false,
    attestation: { required: false, rules: [] },
    fingerprint: null,
  };
  let output: string | undefined;
  for (const { document: doc, path } of inputs) {
    const restrict = (host: string, modes: Mode[]) => {
      policy.modes.set(host, intersect(policy.modes.get(host), modes));
      policy.modeSources.set(host, [...new Set([...(policy.modeSources.get(host) ?? []), path])]);
    };
    for (const [host, value] of Object.entries(doc.hosts ?? {})) restrict(host, value.modes);
    for (const [host, value] of Object.entries(doc.modes ?? {})) restrict(host, [value]);
    if (doc.roles) {
      policy.roles = intersect(
        policy.roles,
        Array.isArray(doc.roles) ? doc.roles : doc.roles.allow,
      );
    }
    if (doc.network && (policy.network === "any" || doc.network === "none")) {
      policy.network = doc.network;
    }
    if (doc.transports) {
      const allowed = Array.isArray(doc.transports) ? doc.transports : doc.transports.allow;
      policy.transports = intersect(
        policy.transports,
        allowed.map((kind) =>
          kind === "offline" ? "file" : kind === "git-marketplace" ? "git" : kind,
        ),
      );
    }
    if (doc.vendors?.allow) policy.vendorAllows.push([...new Set(doc.vendors.allow)].sort());
    policy.vendorDenies.push(...(doc.vendors?.deny ?? []), ...(doc.deny?.origins ?? []));
    // Manifest provenance.mode controls build-time copy diagnostics. Only
    // provenance.strict requires embedded lineage from a legacy install.
    policy.strict ||= doc.provenance?.strict === true;
    if (doc.attestation) {
      const { required, identities, trustedRoot } = doc.attestation;
      policy.attestation.required ||= required === true;
      // Preserve conjunctive lists, including empty lists and overlapping SAN globs.
      if (identities || trustedRoot) policy.attestation.rules.push({ identities, trustedRoot });
    }
    output = doc.repoMaterialize ?? output;
  }
  policy.vendorDenies = [...new Set(policy.vendorDenies)].sort();
  if (inputs.length) {
    // Bind effective restrictions, independent of home paths and YAML ordering.
    policy.fingerprint =
      "sha256:" +
      sha256(
        JSON.stringify({
          trust: trustFingerprint(policy.trust),
          modes: [...policy.modes].sort(),
          roles: policy.roles,
          transports: policy.transports,
          network: policy.network,
          allow: policy.vendorAllows.map((list) => JSON.stringify(list)).sort(),
          deny: policy.vendorDenies,
          strict: policy.strict,
          attestation: {
            required: policy.attestation.required,
            rules: policy.attestation.rules
              .map(({ identities, trustedRoot }) =>
                JSON.stringify({
                  trustedRoot,
                  identities: identities
                    ?.map(({ origin, issuer, san, trustedRoot }) =>
                      JSON.stringify([origin, issuer, san, trustedRoot]),
                    )
                    .sort(),
                }),
              )
              .sort(),
          },
          output,
        }),
      );
  }
  return policy;
}
