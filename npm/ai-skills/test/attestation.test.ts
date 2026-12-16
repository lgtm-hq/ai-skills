import { afterEach, beforeEach, expect, spyOn, test } from "bun:test";
import dns from "node:dns";
import { copyFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { verifyAttestation } from "../lib/attestation.ts";
import type { VerificationRequest } from "../lib/attestation.ts";
import { CHECKOUT_ROOT } from "../lib/paths.ts";
import { mergePolicy } from "../lib/policy/merge.ts";
import { parsePolicy } from "../lib/policy/schema.ts";

const fixtures = join(import.meta.dirname, "fixtures/attestation");
const name = "fixture--tools.tar";
const checksum = readFileSync(
  join(CHECKOUT_ROOT, "tests/fixtures/artifacts/golden", name + ".sha256"),
  "utf8",
);
const identity = {
  origin: "github.com/fixture/artifacts",
  issuer: "https://token.actions.githubusercontent.com",
  san: "https://github.com/fixture/artifacts/.github/workflows/release-artifact.yml@refs/tags/v*",
  trustedRoot: join(fixtures, "private-root.json"),
};
let dir: string;
let path: string;
let bundle: string;

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "attestation-"));
  path = join(dir, name);
  bundle = path + ".sigstore.json";
  copyFileSync(join(fixtures, name + ".sigstore.json"), bundle);
  writeFileSync(path + ".sha256", checksum);
});
afterEach(() => rmSync(dir, { recursive: true, force: true }));

function request(required: boolean, changes = {}): VerificationRequest {
  return {
    path,
    origin: identity.origin,
    digest: "sha256:" + checksum.slice(0, 64),
    policy: { required, rules: [{ identities: [{ ...identity, ...changes }] }] },
  };
}

test("real v0.33.0 release and private timestamped bundle verify without fetch or DNS", () => {
  const offline = (): never => {
    throw new Error("network forbidden");
  };
  const spies = [
    spyOn(globalThis, "fetch").mockImplementation(Object.assign(offline, { preconnect: offline })),
    spyOn(dns, "lookup").mockImplementation(Object.assign(offline, { __promisify__: offline })),
    spyOn(dns.promises, "lookup").mockImplementation(offline),
    spyOn(dns, "resolve").mockImplementation(Object.assign(offline, { __promisify__: offline })),
  ];
  try {
    expect(verifyAttestation(request(true))).toBe("verified");
    // gh attestation download skills-manifest.json -R lgtm-hq/ai-skills
    const manifest = join(dir, "skills-manifest.json");
    const sha = "5faa8f9f5d61887c3c276f4ed93d4d300375e9de62400828030895ce22923f5f";
    writeFileSync(manifest + ".sha256", sha + "  skills-manifest.json\n");
    copyFileSync(join(fixtures, "manifest.sigstore.json"), manifest + ".sigstore.json");
    const origin = "github.com/lgtm-hq/ai-skills";
    const signer = {
      origin,
      issuer: identity.issuer,
      san: `https://${origin}/.github/workflows/release-manifest.yml@refs/tags/v*`,
    };
    const input = {
      path: manifest,
      digest: "sha256:" + sha,
      origin,
      policy: { required: true, rules: [{ identities: [signer] }] },
    };
    expect(verifyAttestation(input)).toBe("verified");
    expect(verifyAttestation({ ...input, tag: "v0.33.0" })).toBe("verified");
    expect(verifyAttestation({ ...input, tag: "v0.33.1" })).toContain("identity mismatch");
    // The default release identity cannot be satisfied by the manifest job.
    expect(verifyAttestation({ ...input, policy: { required: true, rules: [] } })).toContain(
      "identity mismatch",
    );
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  } finally {
    for (const spy of spies) spy.mockRestore();
  }
});

for (const required of [false, true]) {
  test(`required=${required}: signer, source, digest and root fail independently`, () => {
    expect(verifyAttestation(request(required))).toBe("verified");
    for (const overrides of [
      { issuer: "https://other.invalid" },
      { san: identity.san.replaceAll("v*", "v2*") },
    ]) {
      expect(verifyAttestation(request(required, overrides))).toContain("identity mismatch");
    }
    const origin = "github.com/fixture/other";
    expect(verifyAttestation({ ...request(required), origin })).toContain(
      "missing origin identity",
    );
    expect(verifyAttestation({ ...request(required, { origin }), origin })).toContain(
      "identity mismatch",
    );
    expect(verifyAttestation(request(required, { trustedRoot: join(dir, "absent") }))).toContain(
      "unreadable trusted root",
    );
    const replacement = "1".repeat(64);
    writeFileSync(path + ".sha256", replacement + "  " + name + "\n");
    expect(verifyAttestation(request(required))).toContain("subject digest mismatch");
    expect(verifyAttestation({ ...request(required), digest: "sha256:" + replacement })).toContain(
      "subject digest mismatch",
    );
  });

  test(`required=${required}: a corrupt signature cannot be treated as absent`, () => {
    const data = JSON.parse(readFileSync(bundle, "utf8"));
    data.dsseEnvelope.signatures[0].sig = "AAAA";
    writeFileSync(bundle, JSON.stringify(data));
    expect(verifyAttestation(request(required))).toContain("invalid signature");
    rmSync(bundle);
    const result = verifyAttestation(request(required));
    if (required) expect(result).toContain("missing bundle");
    else expect(result).toBe("none");
  });
}

test("every source must accept the same signer, even with overlapping globs", () => {
  const layer = (required: boolean, identities: (typeof identity)[]) => ({
    path: "policy",
    document: parsePolicy({ attestation: { required, identities } }, "repo", true),
  });
  const strict = layer(true, [identity]);
  const narrow = layer(false, [{ ...identity, san: identity.san.replaceAll("*", "1") }]);
  const { attestation: policy } = mergePolicy([strict, narrow]);
  expect(mergePolicy([strict, narrow]).fingerprint).toBe(mergePolicy([narrow, strict]).fingerprint);
  expect(policy.required).toBe(true);
  expect(verifyAttestation({ ...request(false), policy })).toBe("verified");
  for (const other of [
    layer(false, []),
    layer(false, [{ ...identity, issuer: "https://other.invalid" }]),
  ]) {
    const merged = mergePolicy([other, strict]);
    expect(merged.attestation.required).toBe(true);
    expect(verifyAttestation({ ...request(false), policy: merged.attestation })).toStartWith(
      "failed:",
    );
  }
  expect(() => parsePolicy({ attestation: { unknown: true } }, "repo", true)).toThrow(
    "invalid policy",
  );
});
