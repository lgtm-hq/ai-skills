import { UnsupportedCellError } from "../../roles/semantics.ts";
import { verifyPlanOps } from "../execute.ts";
import { routeGate, supportReport } from "../support.ts";
import type { DestinationAdapter } from "../types.ts";
import { CODEX_HOST } from "./host.ts";

const evidence = "docs/parity/evidence/codex";
const project =
  "Codex native-plugin requires user scope. Use --mode repo-materialize for project scope.";

/**
 * Expose the managed engine's route to the gateway registry and parity audit.
 * A legacy KeptSet has no verified artifact digest, closure, policy or parity
 * decision. Only the packaged engine can produce and execute this transaction.
 */
export const codexPluginAdapter: DestinationAdapter = {
  id: "codex-cli",
  hosts: [CODEX_HOST.id],
  modes: ["native-plugin"],
  opKinds: ["write-file", "remove-owned", "host-exec"],
  hostExec: [
    { id: "marketplace", compensated: true },
    { id: "plugin", compensated: true },
  ],
  recovery: "compensating",
  support(request) {
    const reason = request.scope === "project" ? project : routeGate(request, this);
    if (!reason && request.role === "integration") {
      return supportReport(this.id, request, {
        state: "unverified",
        reason: "Managed Codex plugin MCP discovery has no verified invocation evidence.",
      });
    }
    if (request.role === "lifecycle") {
      return supportReport(this.id, request, {
        route: "unavailable",
        state: "platform-unavailable",
        reason: "No verified Codex plugin hook surface.",
      });
    }
    return {
      ...supportReport(
        this.id,
        request,
        reason
          ? { reason, route: "unavailable" }
          : {
              state: "partial",
              lostFields: ["invocation"],
              reason:
                "Codex 0.164.0 could select user-only skills. Managed delivery requires current verified parity.",
            },
      ),
      scopes: [
        { scope: "user", supported: true, evidence: [`${evidence}/skill-user-native-plugin.yaml`] },
        {
          scope: "project",
          supported: false,
          evidence: [`${evidence}/skill-project-native-plugin.yaml`],
        },
      ],
    };
  },
  async plan(input) {
    const role = input.kept.items?.[0]?.role ?? input.role;
    const report = this.support({ ...input, role, localSource: true });
    throw new UnsupportedCellError(
      { ...input, role },
      report.state,
      report.reason ?? "missing managed artifact",
    );
  },
  async verify(plan, env) {
    return verifyPlanOps(plan, env.fs);
  },
};
