import { basename, dirname, join, relative, sep } from "node:path";

import {
  assertSkillSource,
  copyTreeOps,
  existsNoFollow,
  jsonBytes,
  ownedPathHash,
  nullIfAbsent,
  sha256,
  walkTree,
} from "./fs.ts";
import { assertRealDirectories } from "../journal/journal.ts";
import { nativeRoute } from "./hosts.ts";
import { ENVELOPE_ROLE_DIRS } from "./roles.ts";
import { FIRST_PARTY_MARKETPLACE } from "./shared/native-cli.ts";
import { assertInsideRoot, assertSafeSkillName } from "./shared/skill-explode.ts";
import type { AdapterPlan, KeptSet, Op, ReadOnlyFs, Scope } from "./types.ts";

/**
 * Marketplace name the local envelope registers. It matches the published
 * catalog's name so `<plugin>@ai-skills` identities (and uninstall) carry over.
 */
export const ENVELOPE_MARKETPLACE = FIRST_PARTY_MARKETPLACE;

const MARKETPLACE_FILE = join(".claude-plugin", "marketplace.json");
const PLUGIN_FILE = join(".claude-plugin", "plugin.json");

/**
 * Directory a host's local envelope is rendered into.
 *
 * Host CLIs register it as a local marketplace, so it must outlive the
 * install; it sits under the gateway's own `~/.ai-skills` state directory.
 */
export function envelopeRoot(host: string, env: { home: string }): string {
  return join(env.home, ".ai-skills", "native", host);
}

/** A local marketplace directory and the name it registers under. */
export interface EnvelopeTarget {
  root: string;
  marketplace: string;
}

/**
 * The marketplace a host's envelope for one scope lives in (#584).
 *
 * User scope keeps `~/.ai-skills/native/<host>`. Each project gets its own
 * directory, keyed by its real root, so a project render never rewrites the
 * user's filtered source and a user rollback never deletes a source a
 * project still registers. Every name is derived from the canonical absolute
 * directory (`realHome`, the home's real path, plus the envelope's place in
 * it), except the user marketplace a host's earlier installs already
 * registered: an "already exists" answer for a derived name can only be that
 * very directory, never another home's or project's.
 */
export function envelopeTarget(
  host: string,
  scope: Scope,
  env: { home: string; realHome?: string },
  projectRoot?: string,
): EnvelopeTarget {
  const root =
    scope === "user"
      ? envelopeRoot(host, env)
      : join(env.home, ".ai-skills", "native", "projects", projectKeyOf(host, projectRoot), host);
  return {
    marketplace: marketplaceFor(
      host,
      scope,
      join(env.realHome ?? env.home, relative(env.home, root)),
    ),
    root,
  };
}

/** Resolve the supported native link once. No descendant may redirect an operation. */
export async function resolveEnvelope(
  fs: ReadOnlyFs,
  host: string,
  scope: Scope,
  env: { home: string; realHome?: string },
  projectRoot?: string,
) {
  const logical = envelopeTarget(host, scope, env, projectRoot).root;
  const native = join(env.home, ".ai-skills/native");
  const resolved = await canonicalPath(fs, native);
  // Keep the caller's spelling of home (e.g. /var vs /private/var) in
  // receipts unless the native directory itself is redirected.
  const realHome = env.realHome ?? (await canonicalPath(fs, env.home));
  const base = resolved === join(realHome, ".ai-skills/native") ? native : resolved;
  const root = join(base, relative(native, logical));
  const canonicalRoot = join(resolved, relative(native, logical));
  await assertRealDirectories(base, root, "native plugin", undefined, (path) =>
    fs.lstat(path).catch(nullIfAbsent),
  );
  return {
    root,
    canonicalRoot,
    base,
    marketplace: marketplaceFor(host, scope, canonicalRoot),
  };
}

function projectKeyOf(host: string, projectRoot: string | undefined): string {
  if (projectRoot === undefined) {
    throw new Error(`${host}: a project envelope needs the project's real root`);
  }
  return sha256(projectRoot);
}

/**
 * Marketplace name for an envelope whose fully resolved directory is
 * `canonicalRoot`: the host's fixed user name, or a name bound to that
 * exact directory.
 */
export function marketplaceFor(host: string, scope: Scope, canonicalRoot: string): string {
  const route = nativeRoute(host);
  const fixed = scope === "user" && route?.kind === "cli" ? route.userMarketplace : undefined;
  return fixed ?? derivedMarketplace(canonicalRoot);
}

/**
 * The fully resolved path of `path`: its deepest existing ancestor through
 * `realpath` (so every symlinked ancestor, such as a linked
 * `~/.ai-skills/native`, is resolved), plus the not-yet-created rest.
 */
export async function canonicalPath(fs: ReadOnlyFs, path: string): Promise<string> {
  const rest: string[] = [];
  for (let current = path; ; current = dirname(current)) {
    try {
      return join(await fs.realpath(current), ...rest.reverse());
    } catch (error) {
      // Only a component that is genuinely missing lets the walk climb: a
      // dangling link, an unreadable ancestor or an I/O error is refused
      // rather than replaced by a lexical guess.
      if (!isCode(error, "ENOENT")) {
        throw error;
      }
      const exists = await fs.lstat(current).then(
        () => true,
        (missing: unknown) => {
          if (isCode(missing, "ENOENT")) {
            return false;
          }
          throw missing;
        },
      );
      if (exists) {
        throw new Error(`Cannot resolve ${current}: it is a dangling link`, { cause: error });
      }
    }
    if (dirname(current) === current) {
      throw new Error(`Cannot resolve any ancestor of ${path}`);
    }
    rest.push(basename(current));
  }
}

function isCode(error: unknown, code: string): boolean {
  return Boolean(error && typeof error === "object" && "code" in error && error.code === code);
}

/** Name bound to one canonical absolute envelope directory. */
function derivedMarketplace(canonicalRoot: string): string {
  return `${ENVELOPE_MARKETPLACE}-${sha256(canonicalRoot.split(sep).join("/")).slice(0, 12)}`;
}

/**
 * `sha256:<hex>` of the plugin content a render writes (paths relative to
 * the plugin directory, with their hashes): two sources with different bytes
 * never share a pin, whatever their package version says.
 */
export function contentDigest(
  pluginDir: string,
  ops: readonly Op[],
  manifest: { description: string; name: string } = { description: "", name: "" },
): string {
  // The manifest's own inputs count too (its version is derived from this
  // digest, so it is the only field left out).
  const lines: string[] = [
    `manifest\t${JSON.stringify({ description: manifest.description, name: manifest.name })}`,
  ];
  for (const op of ops) {
    if (op.kind === "write-file" || op.kind === "symlink") {
      const path = relative(pluginDir, op.path).split(sep).join("/");
      if (path.startsWith("..") || path === ".claude-plugin/plugin.json") {
        continue;
      }
      lines.push(
        op.kind === "write-file" ? `file\t${path}\t${op.hash}` : `link\t${path}\t${op.target}`,
      );
    }
  }
  return `sha256:${sha256(lines.sort().join("\n"))}`;
}

/**
 * The plugin version a render publishes: the package version with the
 * content digest as semver build metadata, so the host never serves stale
 * content cached under an unchanged version.
 */
export function pinnedVersion(version: string, digest: string): string {
  const hex = digest.replace(/^sha256:/, "").slice(0, 12);
  return `${version}${version.includes("+") ? "." : "+"}sha256.${hex}`;
}

/**
 * Ops that render the kept set as a local plugin marketplace.
 *
 * Layout follows the recorded local-marketplace probe fixture
 * (`tests/fixtures/host-probe`): `<root>/.claude-plugin/marketplace.json`
 * listing `./<plugin>` and `<root>/<plugin>/.claude-plugin/plugin.json` with
 * `skills/<name>/`, plus the role entries (`agents/`, `commands/`, `rules/`)
 * the adapter rendered for the host into `roleOps`. Only kept content is
 * written; files a previous render left under this plugin are removed
 * (hash-checked). Other plugins' entries in the marketplace stay listed.
 */
export async function renderEnvelopeOps(
  fs: ReadOnlyFs,
  root: string,
  kept: KeptSet,
  marketplace: string = ENVELOPE_MARKETPLACE,
  roleOps: readonly Op[] = [],
  configs: AdapterPlan["configs"] = [],
): Promise<{ ops: Op[]; digest: string; version: string }> {
  assertSafeSkillName(kept.pluginId);
  const pluginDir = join(root, kept.pluginId);
  assertInsideRoot(root, pluginDir);
  const payload: Op[] = [];
  for (const skill of kept.skills) {
    assertSafeSkillName(skill.name);
    await assertSkillSource(fs, skill.name, skill.source);
    const dest = join(pluginDir, "skills", skill.name);
    assertInsideRoot(join(pluginDir, "skills"), dest);
    payload.push(...(await copyTreeOps(fs, skill.source, dest)));
  }
  for (const op of roleOps) {
    if (op.kind !== "host-exec") {
      assertInsideRoot(pluginDir, op.path);
    }
  }
  payload.push(...roleOps);
  // The pin binds the plugin to the bytes it serves, not to a version string.
  // Pin config values even on a no-op update, independent of host formatting.
  const entries = configs.flatMap(({ file, claims }) =>
    claims.map(({ path, hash }) =>
      JSON.stringify([relative(pluginDir, file).split(sep).join("/"), path, hash]),
    ),
  );
  const contentHash = contentDigest(
    pluginDir,
    payload.filter((op) => !(op.kind === "write-file" && op.config)),
    {
      description: kept.description,
      name: kept.pluginId,
    },
  );
  const digest = entries.length
    ? "sha256:" + sha256(JSON.stringify([contentHash, ...entries.sort()]))
    : contentHash;
  const version = pinnedVersion(kept.version, digest);
  const pinned = { ...kept, version };
  const content: Op[] = [
    { kind: "mkdir", path: join(root, ".claude-plugin") },
    writeJson(join(root, MARKETPLACE_FILE), {
      name: marketplace,
      owner: { name: "lgtm-hq" },
      plugins: await mergedPluginEntries(fs, join(root, MARKETPLACE_FILE), pinned),
    }),
    { kind: "mkdir", path: join(pluginDir, ".claude-plugin") },
    writeJson(join(pluginDir, PLUGIN_FILE), {
      description: kept.description,
      name: kept.pluginId,
      version,
    }),
    ...payload,
  ];
  const written = new Set(content.flatMap((op) => (op.kind === "write-file" ? [op.path] : [])));
  const removals: Op[] = [];
  for (const entry of await walkTree(fs, pluginDir)) {
    const path = join(pluginDir, entry.relative);
    if (entry.kind === "dir" || (entry.kind === "file" && written.has(path))) {
      continue;
    }
    // Role entries retire only through their owner-aware cleanup
    // (`staleRoleEntryOps`): an unavailable inventory, an unowned or an
    // edited entry is never swept with the rest of the tree.
    if ((ENVELOPE_ROLE_DIRS as readonly string[]).includes(entry.relative.split("/")[0]!)) {
      continue;
    }
    removals.push({ kind: "remove-owned", path, expectHash: await ownedPathHash(fs, path) });
  }
  return { digest, ops: [...removals, ...content], version };
}

/**
 * Marketplace plugin entries after replacing this plugin's entry, sorted by name.
 */
async function mergedPluginEntries(
  fs: ReadOnlyFs,
  path: string,
  kept: KeptSet,
): Promise<Array<Record<string, unknown>>> {
  const entries: Array<Record<string, unknown>> = [];
  if (await existsNoFollow(fs, path)) {
    // Read errors (EACCES, EIO) propagate: the plan fails before any write.
    const text = new TextDecoder().decode(await fs.readFile(path));
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch (error) {
      if (!(error instanceof SyntaxError)) {
        throw error;
      }
      // Fail closed: rewriting from this plugin alone would drop the others.
      throw new Error(
        `Refusing to rewrite malformed marketplace index ${path} (${error.message}); ` +
          "repair or remove it, then reinstall",
      );
    }
    for (const entry of Array.isArray(parsed?.plugins) ? parsed.plugins : []) {
      if (entry && typeof entry.name === "string" && entry.name !== kept.pluginId) {
        entries.push(entry);
      }
    }
  }
  entries.push({
    description: kept.description,
    name: kept.pluginId,
    source: `./${kept.pluginId}`,
    version: kept.version,
  });
  return entries.sort((left, right) =>
    String(left.name) < String(right.name) ? -1 : String(left.name) > String(right.name) ? 1 : 0,
  );
}

/**
 * Merge the marketplace index every plan of one transaction writes to the
 * same envelope: each plan read the index on disk, so without this the last
 * write would drop the other plugins' new entries (and pins). Every such
 * write gets the same merged index (#584).
 *
 * @throws {Error} When an index a plan wrote is not valid JSON.
 */
export function mergeSharedIndexes(plans: readonly AdapterPlan[]): void {
  // The first add of a marketplace in this transaction is checked; a later
  // identical add in the same transaction is that same registration.
  const added = new Set<string>();
  for (const plan of plans) {
    plan.ops.forEach((op, index) => {
      if (op.kind !== "host-exec" || op.step !== "marketplace-add") {
        return;
      }
      const key = JSON.stringify(op.argv);
      if (added.has(key)) {
        plan.ops[index] = { ...op, tolerateAlreadyPresent: true };
      }
      added.add(key);
    });
  }
  const writes = new Map<string, Array<{ plan: AdapterPlan; index: number }>>();
  for (const plan of plans) {
    if (!plan.registration) {
      continue;
    }
    plan.ops.forEach((op, index) => {
      if (
        op.kind === "write-file" &&
        plan.roots.some((root) => op.path === join(root, MARKETPLACE_FILE))
      ) {
        writes.set(op.path, [...(writes.get(op.path) ?? []), { index, plan }]);
      }
    });
  }
  for (const group of writes.values()) {
    if (group.length < 2) {
      continue;
    }
    const decoded = group.map(({ index, plan }) => {
      const op = plan.ops[index] as Extract<Op, { kind: "write-file" }>;
      return {
        index: JSON.parse(new TextDecoder().decode(op.content)) as {
          plugins?: Array<Record<string, unknown>>;
        },
        pluginId: plan.pluginId,
      };
    });
    const own = new Set(decoded.map((item) => item.pluginId));
    const entries = [
      ...(decoded[0]!.index.plugins ?? []).filter((entry) => !own.has(String(entry.name))),
      ...decoded.flatMap(({ index, pluginId }) =>
        (index.plugins ?? []).filter((entry) => entry.name === pluginId),
      ),
    ].sort((left, right) => String(left.name).localeCompare(String(right.name)));
    const content = jsonBytes({ ...decoded[0]!.index, plugins: entries });
    const hash = sha256(content);
    for (const { index, plan } of group) {
      const op = plan.ops[index] as Extract<Op, { kind: "write-file" }>;
      plan.ops[index] = { ...op, content, hash };
    }
  }
}

function writeJson(path: string, value: unknown): Op {
  const content = jsonBytes(value);
  return { kind: "write-file", path, content, hash: sha256(content) };
}
