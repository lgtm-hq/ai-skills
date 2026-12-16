import { Ajv2020 } from "ajv/dist/2020.js";

import manifest from "../../data/schema/ai-skills.v1.schema.json" with { type: "json" };
import schema from "../../data/schema/policy.v1.schema.json" with { type: "json" };
import type { TrustDocument } from "../trust/grants.ts";
import type { Mode, Role } from "../adapters/types.ts";

export type Transport = "npm" | "release-asset" | "git" | "file";
export interface Identity {
  origin: string;
  issuer: string;
  san: string;
  trustedRoot?: string;
}

export interface AttestationRule {
  identities?: Identity[];
  trustedRoot?: string;
}

export interface PolicyDocument {
  trust?: TrustDocument;
  network?: "none" | "artifact-only" | "any";
  attestation?: AttestationRule & { required?: boolean };
  hosts?: Record<string, { modes: Mode[] }>;
  roles?: { allow: Role[] } | Role[];
  vendors?: { allow?: string[]; deny?: string[] };
  transports?: { allow: Transport[] } | (Transport | "offline" | "git-marketplace")[];
  provenance?: { strict?: boolean; mode?: "strict" | "warn" };
  // Manifest v1 also accepts these existing repository-only declarations.
  deny?: { origins?: string[] };
  modes?: Record<string, Mode>;
  repoMaterialize?: "excluded" | "committed";
}

const ajv = new Ajv2020({ ownProperties: true, strictRequired: false, strictTuples: false });
const standalone = ajv.compile<PolicyDocument>(schema);
const embedded = ajv.compile<PolicyDocument>({
  $id: manifest.$id,
  $defs: manifest.$defs,
  $ref: "#/$defs/policy",
});

/** Use the exact published schemas, including the manifest's legacy spellings. */
export function parsePolicy(value: unknown, path: string, repo = false): PolicyDocument {
  const validate = repo ? embedded : standalone;
  if (!validate(value)) {
    const error = validate.errors?.[0];
    throw new Error(
      `${path}: invalid policy: ${ajv.errorsText(validate.errors)} ${JSON.stringify(error?.params)}`,
    );
  }
  return value;
}

/** Reject corrupted source bytes before YAML parsing and name the file to fix. */
export function decodePolicyText(data: Uint8Array, path: string): string {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(data);
  } catch (cause) {
    throw new Error(`${path}: invalid UTF-8`, { cause });
  }
}
