import { CONFIG_ROLES } from "../config.ts";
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
 * The project root a project registration runs in: the one the caller's
 * state session validated and pinned, or (for a dry run or a direct caller)
 * the project's real path with the identity read through `input.fs`. A root
 * whose identity cannot be read is refused.
 *
 * @throws {Error} When no identity can be established.
 */
async function pinnedProjectRoot(input: PlanInput): Promise<{ cwd: string; identity: string }> {
  const given = input.options?.projectRoot;
  if (given) {
    if (typeof given.identity !== "string" || given.identity === "") {
      throw new Error(`${input.host}: the pinned project root ${given.cwd} has no identity`);
    }
    return given;
  }
  const real = await input.fs.realpath(input.env.cwd);
  const info = await input.fs.lstat(real);
  if (
    info.isSymbolicLink() ||
    !info.isDirectory() ||
    info.dev === undefined ||
    info.ino === undefined
  ) {
    throw new Error(`${input.host}: cannot pin the identity of the project root ${real}`);
  }
  return { cwd: real, identity: `${info.dev}:${info.ino}` };
}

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
      roles: ["skill", ...CONFIG_ROLES, ...PROJECTED_ROLES],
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
      // A project registration runs in the root the caller's state session
      // validated and pinned; it is never resolved again here.
      const pinned = hostScope === "project" ? await pinnedProjectRoot(input) : undefined;
      const projectRoot = pinned?.cwd;
      const { root } = envelopeTarget(input.host, hostScope, input.env, projectRoot);
      // A derived name is bound to the fully resolved directory, every linked
      // ancestor included, and that canonical directory is what is registered:
      // a repointed `~/.ai-skills/native` gets another name and path.
      const canonicalRoot = await canonicalPath(input.fs, root);
      const marketplace = marketplaceFor(input.host, hostScope, canonicalRoot);
      const derived = !(hostScope === "user" && route.userMarketplace !== undefined);
      const plugin = `${input.kept.pluginId}@${marketplace}`;
      const scope = cliScopeArgs(input.host, hostScope);
      const addArgv = [
        route.binary,
        "plugin",
        "marketplace",
        "add",
        derived ? canonicalRoot : root,
        ...scope,
      ];
      // There is no host listing to check a mapping against, so "already
      // exists" for a derived name is accepted only when this scope's receipt
      // records this very registration; otherwise the add refuses it. The
      // fixed user name is the recorded `existing-marketplace-kept` deviation.
      const verified =
        !derived ||
        (input.options?.registrations ?? []).some(
          (argv) =>
            argv.length === addArgv.length && argv.every((word, at) => word === addArgv[at]),
        );
      const cwd = pinned ? { cwd: pinned.cwd, cwdIdentity: pinned.identity } : {};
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
        roleEntries.configs,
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
          ...(roleEntries.configs.length ? { configs: roleEntries.configs } : {}),
          ...(Object.keys(roleEntries.aliases).length > 0 ? { aliases: roleEntries.aliases } : {}),
          ops: [
            ...stale.ops,
            ...rendered.ops,
            {
              kind: "host-exec",
              step: "marketplace-add",
              argv: addArgv,
              compensate: null,
              ...cwd,
              tolerateAlreadyPresent: verified,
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
