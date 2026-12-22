import { expect, test } from "bun:test";

import { adapterFor, ADAPTERS } from "../lib/adapters/index.ts";
import { resolveDoctorCapabilities } from "../lib/doctor.ts";
import type { SupportRequest } from "../lib/adapters/types.ts";

const request: SupportRequest = {
  host: "codex",
  mode: "native-plugin",
  role: "skill",
  scope: "user",
  localSource: true,
};

test("Codex exposes the engine route and the measured invocation loss", () => {
  const adapter = adapterFor("codex", "native-plugin");
  expect(ADAPTERS.get("codex-cli")).toBe(adapter);
  expect(adapter.recovery).toBe("compensating");
  expect(adapter.hostExec.every((step) => step.compensated)).toBe(true);
  expect(adapter.support(request)).toMatchObject({
    route: "available",
    state: "partial",
    lostFields: ["invocation"],
  });
  expect(adapter.support({ ...request, scope: "project" }).reason).toContain("repo-materialize");
  expect(adapter.support({ ...request, localSource: false }).route).toBe("unavailable");
  expect(adapter.support({ ...request, role: "workflow" }).route).toBe("unavailable");
});

test("cached capability cannot authorize a legacy Codex install", async () => {
  const capabilities = await resolveDoctorCapabilities(["codex"], undefined, {
    cache: { hosts: {}, schemaVersion: 2 },
    hostCapabilities: { codex: "native" },
    exec: async () => {
      throw new Error("unexpected host call");
    },
  });
  expect(capabilities).toEqual({ codex: "explode" });
});
