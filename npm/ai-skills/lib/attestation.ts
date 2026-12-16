/** Offline GitHub Actions SLSA provenance. Never fetch trust material or log entries. */
import { bundleFromJSON } from "@sigstore/bundle";
import { TrustedRoot } from "@sigstore/protobuf-specs";
import { toSignedEntity, toTrustMaterial, Verifier } from "@sigstore/verify";
import { lstatSync, readFileSync } from "node:fs";
import { basename, isAbsolute } from "node:path";

import snapshot from "../data/trusted_root.json" with { type: "json" };
import type { Policy } from "./policy/merge.ts";
import type { Identity } from "./policy/schema.ts";

export interface VerificationRequest {
  path: string;
  /** Digest of the exact bytes read by the engine, after checking the winning pin. */
  digest: string;
  origin: string;
  tag?: string;
  policy: Policy["attestation"];
}

export type Attestation = "verified" | "none" | `failed:${string}`;

const RELEASE: Identity = {
  origin: "github.com/lgtm-hq/ai-skills",
  issuer: "https://token.actions.githubusercontent.com",
  san: "https://github.com/lgtm-hq/ai-skills/.github/workflows/release-artifact.yml@refs/tags/v*",
};

function roots(path?: string): Verifier[] {
  let documents: unknown[] = [snapshot];
  if (path !== undefined) {
    if (!isAbsolute(path)) throw new Error("expected an absolute root path");
    const text = readFileSync(path, "utf8").trim();
    // gh attestation trusted-root emits JSONL (public and GitHub private instances).
    try {
      documents = [JSON.parse(text)];
    } catch {
      documents = text.split("\n").map((line) => JSON.parse(line));
    }
  }
  return documents.map((document) => {
    const root = TrustedRoot.fromJSON(document);
    if (
      !root.certificateAuthorities.length ||
      !root.mediaType.startsWith("application/vnd.dev.sigstore.trustedroot+json")
    ) {
      throw new Error("invalid trusted root");
    }
    const trust = toTrustMaterial(root);
    // Private GitHub Sigstore uses RFC 3161 timestamps instead of public logs.
    // Only explicit roots without logs can use this profile. Always require time.
    const privateRoot =
      path && !root.tlogs.length && !root.ctlogs.length && root.timestampAuthorities.length;
    return new Verifier(trust, privateRoot ? { tlogThreshold: 0, ctlogThreshold: 0 } : {});
  });
}

function matches(pattern: string, value: string): boolean {
  return pattern.endsWith("*") ? value.startsWith(pattern.slice(0, -1)) : value === pattern;
}

function checkSigner(
  bundle: ReturnType<typeof bundleFromJSON>,
  identity: Identity,
  root?: string,
  tag?: string,
): Attestation {
  let verifiers: Verifier[];
  try {
    verifiers = roots(root);
  } catch {
    return `failed:unreadable trusted root ${root ?? "snapshot"}`;
  }
  const entity = toSignedEntity(bundle);
  if (entity.key.$case !== "certificate") return "failed:invalid signature";
  for (const verifier of verifiers) {
    let signer;
    try {
      signer = verifier.verify(entity).identity;
    } catch {
      continue;
    }
    const san = signer?.subjectAlternativeName;
    // Fulcio SourceRepositoryURI is a DER UTF8String on the verified leaf.
    const repository = entity.key.certificate
      .extension("1.3.6.1.4.1.57264.1.12")
      ?.valueObj.subs[0]?.value.toString("utf8");
    if (
      repository !== `https://${identity.origin}` ||
      signer?.extensions?.issuer !== identity.issuer ||
      !san ||
      (tag !== undefined && !san.endsWith(`@refs/tags/${tag}`)) ||
      !matches(identity.san, san)
    )
      return "failed:identity mismatch";
    return "verified";
  }
  return "failed:invalid signature or stale trusted root";
}

function checkBundle(request: VerificationRequest, text: string): Attestation {
  const { path, origin, digest, policy } = request;
  const rules = policy.rules.length ? policy.rules : [{}];
  const bundle = bundleFromJSON(JSON.parse(text));
  if (bundle.content.$case !== "dsseEnvelope") return "failed:invalid signature";
  const envelope = bundle.content.dsseEnvelope;
  if (envelope.payloadType !== "application/vnd.in-toto+json" || envelope.signatures.length !== 1) {
    return "failed:invalid signature";
  }
  // An explicit empty list denies all. Each layer must authenticate the same
  // signed envelope under its own trust anchor, even when SAN globs overlap.
  for (const rule of rules) {
    const candidates = (rule.identities ?? [RELEASE]).filter((item) => item.origin === origin);
    if (!candidates.length) return `failed:missing origin identity for ${origin}`;
    let result: Attestation = "failed:identity mismatch";
    for (const identity of candidates) {
      result = checkSigner(bundle, identity, identity.trustedRoot ?? rule.trustedRoot, request.tag);
      if (result === "verified") break;
    }
    if (result !== "verified") return result;
  }
  const statement = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(envelope.payload));
  if (
    statement?._type !== "https://in-toto.io/Statement/v1" ||
    statement.predicateType !== "https://slsa.dev/provenance/v1" ||
    statement.predicate?.buildDefinition?.externalParameters?.workflow?.repository !==
      `https://${origin}`
  ) {
    return "failed:identity mismatch in SLSA provenance";
  }
  const subjects = Array.isArray(statement.subject)
    ? statement.subject.filter((item: { name?: string }) => item?.name === basename(path))
    : [];
  if (subjects.length !== 1 || subjects[0]?.digest?.sha256 !== digest.slice(7)) {
    return "failed:subject digest mismatch";
  }
  return "verified";
}

export function verifyAttestation(request: VerificationRequest): Attestation {
  const bundlePath = request.path + ".sigstore.json";
  try {
    if (!lstatSync(bundlePath, { throwIfNoEntry: false })) {
      return request.policy.required ? `failed:missing bundle ${basename(bundlePath)}` : "none";
    }
    const checksum = readFileSync(request.path + ".sha256", "utf8");
    const expected = `${request.digest.slice(7)}  ${basename(request.path)}`;
    if (
      !/^sha256:[a-f0-9]{64}$/.test(request.digest) ||
      (checksum !== expected && checksum !== expected + "\n")
    )
      return "failed:subject digest mismatch";
    return checkBundle(request, readFileSync(bundlePath, "utf8"));
  } catch {
    return "failed:invalid signature or unreadable bundle";
  }
}
