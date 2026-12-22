import { CONFIG_ROLES, configSupport } from "../config.ts";
import nodePath, { dirname, join, relative, sep } from "node:path";

import { assertRealDirectories } from "../../journal/journal.ts";
import { verifyPlanOps } from "../execute.ts";
import {
  assertSkillSource,
  copyTreeOps,
  existsNoFollow,
  jsonBytes,
  nullIfAbsent,
  ownedPathHash,
  sha256,
  walkTree,
} from "../fs.ts";
import { hostPluginsRoot } from "../hosts.ts";
import {
  envelopeRoleOps,
  gatePlanSkills,
  ownRecordedHash,
  refuseUnsupportedScope,
  roleSupport,
  staleRoleEntryOps,
  withProjections,
} from "../roles.ts";
import { nativeScopeGate, routeGate, supportReport, withScopes } from "../support.ts";
import { isProjectedRole, PROJECTED_ROLES } from "../../roles/cells.ts";
import type {
  AdapterPlan,
  DestinationAdapter,
  Op,
  PlanInput,
  SupportReport,
  SupportRequest,
} from "../types.ts";
import {
  assertInsideRoot,
  assertSafePluginId,
  assertSafeSkillName,
  PLUGIN_MANIFEST,
  PLUGIN_MANIFESTS,
} from "./drop.ts";
import { CURSOR_HOST } from "./host.ts";

/** A `node:path` implementation (`path.win32` or `path.posix`). */
type PlatformPath = typeof nodePath.posix;

const DROP_HOSTS = [CURSOR_HOST.id];

/**
 * Support for one Cursor tree-drop cell.
 *
 * Project scope is refused: the #563 IDE probe recorded six
 * `adapter-missing/absent` project-native cells, so `repo-materialize` is
 * the measured alternative there (#584).
 */
function dropSupport(request: SupportRequest): SupportReport {
  const reason = routeGate(request, {
    hosts: DROP_HOSTS,
    modes: ["native-plugin"],
    roles: ["skill", ...CONFIG_ROLES, ...PROJECTED_ROLES],
  });
  if (reason) {
    return withScopes(supportReport("cursor-drop", request, { route: "unavailable", reason }));
  }
  const scoped = nativeScopeGate(request);
  if (scoped) {
    return withScopes(supportReport("cursor-drop", request, scoped));
  }
  if (isProjectedRole(request.role)) {
    return withScopes(roleSupport("cursor-drop", request, supportReport("cursor-drop", request)));
  }
  return withScopes(configSupport(request, supportReport("cursor-drop", request)));
}

/**
 * Cursor local plugin drop: assemble `<plugins>/<id>/` from the kept skills.
 *
 * The plan writes the manifests (`.cursor-plugin/plugin.json`, the envelope
 * the #563 probe measured, and `.claude-plugin/plugin.json`) and every kept
 * skill file, replaces owned files under `skills/` (hash-checked) and never
 * touches untracked files outside `skills/`, matching the staging/`.bak` swap
 * in `installCursorPlugin`. Role entries (`rules/`, `agents/`, `commands/`)
 * are replaced or retired only when this package's receipt owns them and they
 * still hold the installed hash. Unowned plugin files block installation, except for
 * shared hook and MCP configs guarded by the per-key editor.
 */
export const cursorDropAdapter: DestinationAdapter = {
  id: "cursor-drop",
  detectPolicyMarkers(env) {
    // #563 establishes the public setting and its effect, but no disk key.
    // Accept an explicit observation from the administrator's environment.
    const source = "AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS";
    const value = env[source];
    if (value !== undefined && value !== "true" && value !== "false") {
      throw new Error(`${source} must be true or false`);
    }
    return {
      names: value === "false" ? ["local-plugin-import-disabled"] : [],
      removes: value === "false" ? ["native-plugin"] : [],
      source: value === undefined ? "unobserved" : source,
      version: "1",
    };
  },
  hosts: DROP_HOSTS,
  modes: ["native-plugin"],
  opKinds: ["mkdir", "write-file", "symlink", "remove-owned"],
  hostExec: [],
  recovery: "reversible",
  support: dropSupport,
  async plan(input: PlanInput): Promise<AdapterPlan> {
    // Project scope is refused before anything is read (#584).
    refuseUnsupportedScope(input);
    const support = dropSupport({ ...input, localSource: true });
    if (support.route === "unavailable") {
      throw new Error(`cursor-drop cannot plan ${input.host}: ${support.reason}`);
    }
    assertSafePluginId(input.kept.pluginId);
    const pluginsRoot = hostPluginsRoot(input.host, { ...input.env, scope: input.scope })!;
    const pluginDir = join(pluginsRoot, input.kept.pluginId);
    await assertRealDirectories(
      input.scope === "project" ? input.env.cwd : input.env.home,
      pluginDir,
      "native-plugin",
      undefined,
      (path) => input.fs.lstat(path).catch(nullIfAbsent),
    );
    const existing = await walkTree(input.fs, pluginDir);
    // Shared registrations can outlive an uninstall. The per-key editor
    // guards these files. All other unowned plugin content still blocks.
    const occupied = existing.some(
      (entry) =>
        entry.kind !== "dir" &&
        !(entry.kind === "file" && ["mcp.json", "hooks/hooks.json"].includes(entry.relative)),
    );
    const replace = input.options?.replace ?? input.owned.length > 0;
    if (occupied && !replace) {
      throw new Error(`Refusing to overwrite unowned Cursor plugin at ${pluginDir}`);
    }
    // Role entries and skill restrictions are judged before any op exists.
    const roleEntries = await envelopeRoleOps(input, pluginDir);
    const skillRecords = await gatePlanSkills(input);
    const content: Op[] = [{ kind: "mkdir", path: pluginDir }];
    for (const skill of input.kept.skills) {
      // Same checks the engine applies before copying, so a plan never composes
      // a path outside the plugin's skills directory.
      assertSafeSkillName(skill.name);
      await assertSkillSource(input.fs, skill.name, skill.source);
      const dest = join(pluginDir, "skills", skill.name);
      assertInsideRoot(join(pluginDir, "skills"), dest);
      content.push(...(await copyTreeOps(input.fs, skill.source, dest)));
    }
    const manifest = jsonBytes({
      description: input.kept.description,
      name: input.kept.pluginId,
      version: input.kept.version,
    });
    const manifestNotes: string[] = [];
    for (const relative of PLUGIN_MANIFESTS) {
      const path = join(pluginDir, relative);
      // A manifest is replaced only while it is the gateway's own: recorded
      // for this package with the bytes it installed (or already identical).
      // An edited one, or one the receipt never gave this package (a
      // user-created Cursor manifest found on upgrade), is kept as it is.
      if (!(await replaceableManifest(input, path))) {
        manifestNotes.push(
          `kept ${path}: not recorded as this package's with its current bytes (left unclaimed)`,
        );
        continue;
      }
      content.push({ kind: "mkdir", path: dirname(path) });
      content.push({ kind: "write-file", path, content: manifest, hash: sha256(manifest) });
    }
    content.push(...roleEntries.ops);
    const overwritten = new Set(
      content.flatMap((op) => (op.kind === "write-file" ? [op.path] : [])),
    );
    const stale = await staleRoleEntryOps(input, pluginDir, existing, roleEntries.written);
    const removals: Op[] = [...stale.ops];
    for (const entry of existing) {
      if (entry.kind === "dir" || !entry.relative.startsWith("skills/")) {
        continue;
      }
      const path = join(pluginDir, entry.relative);
      if (entry.kind === "file" && overwritten.has(path)) {
        continue;
      }
      removals.push({
        kind: "remove-owned",
        path,
        expectHash: await ownedPathHash(input.fs, path),
      });
    }
    return withProjections(
      {
        adapter: "cursor-drop",
        host: input.host,
        role: input.role,
        mode: input.mode,
        scope: input.scope,
        pluginId: input.kept.pluginId,
        recovery: "reversible",
        roots: [pluginDir],
        // Every directory from the home (or project) down to each entry must be
        // real, so a symlinked plugin tree cannot redirect writes outside it.
        base: input.scope === "project" ? input.env.cwd : input.env.home,
        ops: [...removals, ...content],
        support,
        notes: [...manifestNotes, ...roleEntries.notes, ...stale.notes],
        owns: { files: ownedFiles(pluginDir, content), root: pluginDir },
        // Without an inventory the installed role entries and their records stay.
        inventory: input.kept.items === undefined ? ["skill"] : ["skill", ...PROJECTED_ROLES],
        ...(roleEntries.configs.length ? { configs: roleEntries.configs } : {}),
        ...(Object.keys(roleEntries.aliases).length > 0 ? { aliases: roleEntries.aliases } : {}),
      },
      [...roleEntries.records, ...skillRecords],
    );
  },
  verify(plan, env) {
    return verifyPlanOps(plan, env.fs);
  },
};

/**
 * Whether a plugin manifest may be (re)written and so claimed: it is absent,
 * or this package's receipt records it with the hash it still has. A
 * manifest the receipt does not give this package is never claimed, even
 * when its bytes already match (a user's own copy stays theirs and survives
 * uninstall). Without any receipt (a legacy lock) only the Claude-compatible
 * manifest the lock always owned is rewritten, whatever the other one holds.
 */
async function replaceableManifest(input: PlanInput, path: string): Promise<boolean> {
  if (!(await existsNoFollow(input.fs, path))) {
    return true;
  }
  const current = await ownedPathHash(input.fs, path);
  if (input.options?.ownedHashes === undefined) {
    // A legacy lock only ever owned the Claude-compatible manifest; matching
    // bytes never make a Cursor manifest the gateway's.
    return isLegacyManifest(path);
  }
  return ownRecordedHash(input, path) === current;
}

/**
 * Whether `path` is the Claude-compatible manifest a legacy lock always
 * owned. `PLUGIN_MANIFEST` is POSIX; the comparison uses the platform's own
 * separators (`.claude-plugin\\plugin.json` on Windows).
 */
export function isLegacyManifest(path: string, api: PlatformPath = nodePath): boolean {
  return api.normalize(path).endsWith(`${api.sep}${api.join(...PLUGIN_MANIFEST.split("/"))}`);
}

/**
 * Files a drop plan leaves under the plugin directory, keyed like `hashTree`.
 */
function ownedFiles(pluginDir: string, ops: Op[]): Record<string, string> {
  const files: Record<string, string> = {};
  for (const op of ops) {
    if (op.kind === "write-file" && !op.shared) {
      files[relative(pluginDir, op.path).split(sep).join("/")] = op.hash;
    } else if (op.kind === "symlink") {
      files[relative(pluginDir, op.path).split(sep).join("/")] = sha256(`symlink:${op.target}`);
    }
  }
  return files;
}
