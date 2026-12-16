import { join } from "node:path";

import { PROJECTED_ROLES } from "../../roles/cells.ts";
import { verifyPlanOps } from "../execute.ts";
import { walkTree } from "../fs.ts";
import {
  envelopeRoleOps,
  gatePlanSkills,
  refuseUnsupportedScope,
  roleSupport,
  staleRoleEntryOps,
  withProjections,
} from "../roles.ts";
import {
  canonicalPath,
  ENVELOPE_MARKETPLACE,
  envelopeTarget,
  marketplaceFor,
  renderEnvelopeOps,
} from "../envelope.ts";
import { nativeScopeGate, routeGate, supportReport, withScopes } from "../support.ts";
import type {
  AdapterId,
  AdapterPlan,
  Deviation,
  DestinationAdapter,
  HostDefinition,
  PlanInput,
  Scope,
  SupportReport,
  SupportRequest,
} from "../types.ts";
import { cliScopeArgs } from "./native-cli.ts";

const MARKETPLACE_REUSED: Deviation = {
  id: "existing-marketplace-kept",
  detail:
    `An already registered "${ENVELOPE_MARKETPLACE}" user marketplace is accepted as is ` +
    "(already exists), so the host may still resolve plugins from that registration",
  issue: "#584",
};

/**
 * Native plugin delivery through a host's plugin CLI.
 *
 * The plan renders the kept set as a local marketplace envelope and
 * registers that directory: `~/.ai-skills/native/<host>` for user scope, a
 * directory of its own for each project (`envelopeTarget`). It never passes a
 * remote repository or strips a ref, and the published version carries the
 * content digest. Scope follows the host evidence (#584): a host CLI with a
 * scope flag (Claude Code) gets `--scope` on marketplace add, install and
 * uninstall, and project-scoped commands run in the recorded project root; a
 * scope the host cannot serve (Copilot project) is refused before any op
 * exists. The marketplace registration is disclosed as irreversible (v1
 * never removed it); the plugin install is compensated by uninstall at the
 * same scope unless the host reported it already present.
 */
export function createCliAdapter(host: HostDefinition): DestinationAdapter {
  const route = host.native;
  if (route?.kind !== "cli") {
    throw new Error(`${host.id} has no CLI native route`);
  }
  const id: AdapterId = route.adapter;
  const hosts = [host.id];
  // Only the fixed user marketplace name can collide with another source.
  const deviationsFor = (scope: Scope) =>
    scope === "user" && route.userMarketplace !== undefined ? [MARKETPLACE_REUSED] : [];
  const support = (request: SupportRequest): SupportReport => {
    const reason = routeGate(request, {
      hosts,
      modes: ["native-plugin"],
      roles: ["skill", ...PROJECTED_ROLES],
    });
    // An unsupported host scope is refused whatever the role.
    const scoped = reason ? null : nativeScopeGate(request);
    if (scoped) {
      return withScopes(supportReport(id, request, scoped));
    }
    return withScopes(
      roleSupport(
        id,
        request,
        supportReport(
          id,
          request,
          reason ? { route: "unavailable", reason } : { deviations: deviationsFor(request.scope) },
        ),
      ),
    );
  };
  return {
    id,
    hosts,
    modes: ["native-plugin"],
    opKinds: ["mkdir", "write-file", "remove-owned", "symlink", "host-exec"],
    hostExec: [
      {
        id: "marketplace-add",
        compensated: false,
        irreversible: "the local marketplace registration stays after rollback",
      },
      { id: "plugin-install", compensated: true },
    ],
    recovery: "compensating",
    support,
    async plan(input: PlanInput): Promise<AdapterPlan> {
      // An unsupported host scope is refused before anything is read.
      refuseUnsupportedScope(input);
      const report = support({ ...input, localSource: true });
      if (report.route === "unavailable") {
        throw new Error(`${id} cannot plan ${input.host}: ${report.reason}`);
      }

      if (input.kept.version.trim() === "") {
        throw new Error(
          `${id} cannot plan ${input.host}: the artifact has no pinned version, so the ` +
            "host would track a moving source",
        );
      }
      // The host registers where the request asks: a project registration
      // runs in the project's real root and serves its own marketplace.
      const hostScope = input.scope;
      const projectRoot =
        hostScope === "project" ? await input.fs.realpath(input.env.cwd) : undefined;
      const { root } = envelopeTarget(input.host, hostScope, input.env, projectRoot);
      // A derived name is bound to the fully resolved directory, every linked
      // ancestor included: a repointed `~/.ai-skills/native` gets another name,
      // so an "already exists" answer can only be this very directory.
      const marketplace = marketplaceFor(
        input.host,
        hostScope,
        await canonicalPath(input.fs, root),
      );
      const plugin = `${input.kept.pluginId}@${marketplace}`;
      const scope = cliScopeArgs(input.host, hostScope);
      // The root's identity is pinned at plan time and checked again before
      // every project command, so a directory swapped in later is refused.
      const rootInfo =
        projectRoot === undefined ? null : await input.fs.lstat(projectRoot).catch(() => null);
      const cwd =
        projectRoot === undefined
          ? {}
          : {
              cwd: projectRoot,
              ...(rootInfo?.dev === undefined || rootInfo.ino === undefined
                ? {}
                : { cwdIdentity: `${rootInfo.dev}:${rootInfo.ino}` }),
            };
      // Role entries and skill restrictions are judged before any op exists,
      // against the scope the host registration really reaches.
      const effective = { effectiveScope: hostScope };
      const pluginDir = join(root, input.kept.pluginId);
      const roleEntries = await envelopeRoleOps(input, pluginDir, effective);
      const skillRecords = await gatePlanSkills(input, effective);
      // Role entries retire only through the owner-aware cleanup.
      const stale = await staleRoleEntryOps(
        input,
        pluginDir,
        await walkTree(input.fs, pluginDir),
        roleEntries.written,
      );
      const rendered = await renderEnvelopeOps(
        input.fs,
        root,
        input.kept,
        marketplace,
        roleEntries.ops,
      );
      return withProjections(
        {
          adapter: id,
          host: input.host,
          role: input.role,
          mode: input.mode,
          scope: input.scope,
          registration: {
            digest: rendered.digest,
            hostScope,
            marketplace,
            ...(projectRoot === undefined ? {} : { projectRoot }),
          },
          pluginId: input.kept.pluginId,
          recovery: "compensating",
          roots: [root],
          ...(Object.keys(roleEntries.aliases).length > 0 ? { aliases: roleEntries.aliases } : {}),
          ops: [
            ...stale.ops,
            ...rendered.ops,
            {
              kind: "host-exec",
              step: "marketplace-add",
              argv: [route.binary, "plugin", "marketplace", "add", root, ...scope],
              compensate: null,
              ...cwd,
              // A derived name can only be this directory; the fixed user
              // name is the recorded `existing-marketplace-kept` deviation.
              tolerateAlreadyPresent: true,
            },
            {
              kind: "host-exec",
              step: "plugin-install",
              argv: [route.binary, "plugin", "install", plugin, ...scope],
              compensate: [route.binary, "plugin", "uninstall", plugin, ...scope],
              ...cwd,
              tolerateAlreadyPresent: true,
            },
          ],
          support: report,
          notes: [...roleEntries.notes, ...stale.notes],
          inventory: input.kept.items === undefined ? ["skill"] : ["skill", ...PROJECTED_ROLES],
        },
        [...roleEntries.records, ...skillRecords],
      );
    },
    verify(plan, env) {
      return verifyPlanOps(plan, env.fs);
    },
  };
}
