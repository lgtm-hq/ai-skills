import { isConfig } from "./adapters/config.ts";
import { readConfigRules } from "./profile.ts";
import { existsSync } from "node:fs";
import { lstat } from "node:fs/promises";
import type { rm } from "node:fs/promises";
import { homedir } from "node:os";
import { join, relative, sep } from "node:path";

import {
  loadBakedPlugin,
  loadBakedPlugins,
  loadBundles,
  loadVendors,
  retiredPluginMessage,
  unknownBundleMessage,
} from "./catalog.ts";
import type { VendorRecord } from "./catalog.ts";
import {
  agentProjector,
  agentSkillsRoot,
  allAgentSkillRoots,
  isCliOwnedNativeInstall,
  LOCKFILE_VERSION,
  mergeLockEntries,
  otherPluginSkillNames,
  PROJECTOR_EXPLODE,
  PROJECTOR_NATIVE,
  reconcileLock,
  skillNamesFromFiles,
  stampDelivery,
} from "./lockfile.ts";
import type { LockEnvironment } from "./lockfile.ts";
import { gatewayVersion, singleSkillNote } from "./help.ts";
import { resolveScope } from "./options.ts";
import { getPackageVersion } from "./package-version.ts";
import { defaultProfilePath, readProfileModes, writeProfileModes } from "./profile.ts";
import {
  candidateModes,
  checkCatalogPackage,
  detectPolicyMarkers,
  requireMode,
  requireTransport,
  requireUnsignedCatalogAllowed,
} from "./policy/evaluate.ts";
import { loadPolicy } from "./policy/load.ts";
import type { PolicyInputs } from "./policy/load.ts";
import {
  resolveDoctorCapabilities,
  ensureHostCapability,
  removeLockedAgentProjection,
} from "./doctor.ts";
import { assertProjectorSupported, resolveProjector } from "./adapters/defaults.ts";
import {
  assertNativeScope,
  hostIds,
  hostPluginsRoot,
  nativeRoute,
  nativeScopeRejection,
} from "./adapters/hosts.ts";
import { assertDeliverableRecords, cliRecordFields } from "./adapters/shared/cli-registrations.ts";
import { pinnedExecRoot } from "./adapters/shared/native-cli.ts";
import type { PinnedRoot } from "./adapters/shared/native-cli.ts";
import { findCatalogSourceRoot, ownedPluginTreeFiles } from "./adapters/cursor/drop.ts";
import { assertPlansInsideRoots, PlanApplyError, planOps } from "./adapters/execute.ts";
import { nodeReadOnlyFs } from "./adapters/fs.ts";
import type { AdapterPlan, CliRegistration, KeptItem, Mode } from "./adapters/types.ts";
import { defaultStoreRoot, resolveExplodeSourceSkills } from "./adapters/shared/skill-explode.ts";
import {
  adapterFingerprints,
  cachedCapabilities,
  composeInstallPlans,
  formatPlans,
  irreversibleEffects,
  receiptDelivery,
} from "./install-plan.ts";
import {
  aliasKey,
  modeFromProjector,
  modeScopeGate,
  projectorFor,
  scopeFromState,
} from "./modes/plan.ts";
import { hiddenOutputCheck, managedExcludePaths, readRepoContext } from "./modes/repo.ts";
import type { GitRunner } from "./modes/repo.ts";
import type { InstallComposition } from "./install-plan.ts";
import { readInstallState, readMarketplaceAdds, readReceipt } from "./journal/receipts.ts";
import type { Receipt } from "./journal/receipts.ts";
import { withStateSession } from "./journal/recover.ts";
import type { JournalHooks, StateSession } from "./journal/recover.ts";
import {
  buildSkillsArguments,
  handOffUnmanaged,
  runSkills,
  UNMANAGED_HANDOFF_LABEL,
  unmanagedRequiredMessage,
} from "./skills-runner.ts";
import {
  createClackUi,
  formatGatewayUpdateNotice,
  formatInstallCounts,
  formatInstalledSummary,
  formatSkillStatusSuffix,
  KNOWN_AGENTS,
  VENDOR_DRIFT_SUFFIX,
} from "./ui.ts";
import { checkGatewayUpdate, checkSkillDrift, checkVendorDrift } from "./update-check.ts";
import { resolvePackagedRuntime, runPackagedRuntime } from "./runtime.ts";

/**
 * Hand an artifact install/update to the bundled Python engine unchanged.
 *
 * Digest verification, subtractive filtering, origin denies and the consumer
 * profile are engine semantics (ADR 0008); the launcher only forwards the
 * arguments and lets the engine own output and exit status. Without a bundled
 * payload this is a launcher diagnostic, never a TypeScript fallback.
 *
 * @throws {Error} When this installation ships no bundled engine.
 */
export async function delegateArtifactCommand(
  argv: string[],
  dependencies: {
    resolveRuntime?: typeof resolvePackagedRuntime;
    run?: typeof runPackagedRuntime;
  } = {},
): Promise<void> {
  const runtime = (dependencies.resolveRuntime ?? resolvePackagedRuntime)();
  if (!runtime) {
    throw new Error(
      "--exclude, --deny-origin, --digest, --artifacts, --frozen, --dry-run and --json " +
        "are evaluated by the bundled ai-skills engine, which this installation does not include",
    );
  }
  await (dependencies.run ?? runPackagedRuntime)(runtime, argv);
}

/**
 * Fill unset install selections through the home/cart wizard.
 *
 * The wizard offers whole first-party and vendor bundles, then asks for
 * agents and scope once.
 * Scope defaults to global, installs symlink (not copy), and uses overwrite
 * for the gateway fail-closed `--on-conflict` API without prompting.
 */
export async function completeInteractively(
  options: {
    agents: string[];
    bundle: string | null;
    copy: boolean;
    global: boolean;
    onConflict: string | null;
    project: boolean;
    skills: string[];
    unmanaged?: boolean;
    vendor: string | null;
    yes: boolean;
  },
  ui: ReturnType<typeof createClackUi> = createClackUi(),
  dependencies: WizardDependencies = {},
): Promise<typeof options & { installBatches: InstallBatch[] }> {
  ui.intro(`ai-skills gateway v${gatewayVersion()}`);
  const sourceRoot =
    dependencies.sourceRoot === undefined
      ? findCatalogSourceRoot(dependencies.lockEnvironment?.cwd)
      : dependencies.sourceRoot;

  // CLI already named a source/skills: honor it instead of discarding into an empty cart.
  if (options.vendor || options.bundle || options.skills.length > 0) {
    const installBatches = await batchesFromCliOptions(options);
    if (!options.unmanaged) {
      const bakedRoots = installBatches.some((batch) => batch.vendor)
        ? new Map(
            (await loadBakedPlugins()).plugins.map((plugin) => [plugin.id, plugin.pluginRoot]),
          )
        : null;
      const missing = installBatches.find((batch) => {
        const root = batch.vendor ? (bakedRoots?.get(batch.pluginId) ?? null) : sourceRoot;
        return !hasBundleSource(root, batch.skills);
      });
      if (missing) {
        throw new Error(unmanagedRequiredMessage(missing.pluginId));
      }
    }
    return finishInteractiveInstall(options, ui, installBatches);
  }

  const bundles = await loadBundles();
  const vendors = await loadVendors();
  const signals = await gatherWizardSignals(options, vendors, dependencies);
  if (signals.gatewayUpdate) {
    ui.note(formatGatewayUpdateNotice(signals.gatewayUpdate), "Update available");
  }
  const installedSummary = formatInstalledSummary(signals.lock);
  if (installedSummary) {
    ui.note(installedSummary, "Installed");
  }
  const choices = await buildPluginChecklist(bundles, vendors, signals, {
    sourceRoot,
    unmanaged: options.unmanaged,
  });
  if (choices.length === 0) {
    throw new Error(
      "No skill bundles available. Run from an ai-skills checkout or pass --unmanaged.\n" +
        singleSkillNote(),
    );
  }
  const visible = new Set(choices.map((choice) => choice.value));
  if (Object.keys(bundles.groups).some((id) => !visible.has(id))) {
    ui.note("Some first-party bundles need an ai-skills checkout. Pass --unmanaged to list them.");
  }
  const selected = await cancelable(
    ui,
    ui.multiselect({
      message: `Install whole skill bundles (--bundle <id>, alias --skill <id>)\n${singleSkillNote()}`,
      options: choices,
      required: false,
    }),
  );
  const cart = partitionPluginSelection(selected);
  const installBatches = await batchesFromCart(cart);
  if (installBatches.length === 0) {
    throw new Error("Install cancelled");
  }

  return finishInteractiveInstall(options, ui, installBatches);
}

/**
 * Ask agents/scope/advanced once, then return shared options plus install batches.
 */
async function finishInteractiveInstall(
  options: {
    agents: string[];
    bundle: string | null;
    copy: boolean;
    global: boolean;
    onConflict: string | null;
    project: boolean;
    skills: string[];
    unmanaged?: boolean;
    vendor: string | null;
    yes: boolean;
  },
  ui: ReturnType<typeof createClackUi>,
  installBatches: InstallBatch[],
): Promise<typeof options & { installBatches: InstallBatch[] }> {
  options.bundle = null;
  options.vendor = null;
  options.skills = [];

  if (options.agents.length === 0) {
    const selected = await cancelable(
      ui,
      ui.multiselect({
        message: "Install into which agents?",
        options: [
          ...KNOWN_AGENTS,
          {
            value: "__detect__",
            label: "Detect installed agents (unmanaged skills CLI handoff, no gateway lock)",
          },
        ],
        initialValues: KNOWN_AGENTS.map((agent) => agent.value),
        required: true,
      }),
    );
    if (selected.length === 1 && selected[0] === "__detect__") {
      options.agents = [];
      options.unmanaged = true;
      ui.note(
        "Leaving agents unset so the upstream skills CLI can detect targets. This is an " +
          "unmanaged handoff: the gateway records no lock, ownership or recovery.",
        "Agent detection",
      );
    } else {
      options.agents = selected.filter((agent) => agent !== "__detect__");
    }
  }

  if (!options.global && !options.project) {
    const scope = await cancelable(
      ui,
      ui.select({
        message: "Install scope",
        options: [
          { value: "global", label: "Global (user home — recommended)" },
          { value: "project", label: "Project (this repository)" },
        ],
        initialValue: "global",
      }),
    );
    options.global = scope === "global";
    options.project = scope === "project";
  }

  // Symlink is the default; only offer copy as an advanced opt-in.
  if (!options.copy) {
    const advanced = await cancelable(
      ui,
      ui.confirm({
        message: "Show advanced options (copy files instead of symlink)?",
        initialValue: false,
      }),
    );
    if (advanced) {
      options.copy = await cancelable(
        ui,
        ui.confirm({
          message: "Copy files into each agent instead of symlinking from ~/.agents/skills?",
          initialValue: false,
        }),
      );
    }
  }

  if (!options.onConflict) {
    // Gateway still requires an explicit policy for -y; interactive defaults to
    // overwrite so we do not ask a jargon question for a no-op upstream flag.
    options.onConflict = "overwrite";
  }

  ui.outro("Starting install…");
  return { ...options, installBatches };
}

/**
 * Gather installed-state and update signals for the wizard (all soft-fail).
 *
 * Network checks start first and run concurrently with the local lockfile read;
 * each self-resolves within its timeout so the wizard never blocks beyond it.
 * Any failure degrades to "no signal" — the prompt flow itself never breaks.
 */
async function gatherWizardSignals(
  options: { global: boolean; project: boolean },
  vendors: { vendors: Array<{ id: string; repo: string; sha: string }> },
  dependencies: WizardDependencies,
): Promise<WizardSignals> {
  const gatewayPromise = checkGatewayUpdate(dependencies);
  const vendorDriftPromise = checkVendorDrift(vendors.vendors, dependencies);
  const lock = await readWizardLock(options, dependencies.lockEnvironment);
  const [gatewayUpdate, driftedVendors] = await Promise.all([gatewayPromise, vendorDriftPromise]);
  return {
    lock,
    gatewayUpdate,
    driftedVendors,
    driftedSkills: checkSkillDrift(lock, { vendors: vendors.vendors }),
  };
}

/**
 * Read the lockfile state backing the wizard's installed/drift signals.
 *
 * With an explicit scope flag the matching lockfile is read alone. Before the
 * wizard has asked for scope (both flags unset) the user may still pick either
 * scope, so global and project lockfiles are merged — a skill installed in
 * either scope is marked installed, with project entries winning on conflict.
 * Each read soft-fails to empty: malformed lockfiles fail installs loudly
 * elsewhere, signals stay silent.
 */
async function readWizardLock(
  options: { global: boolean; project: boolean },
  lockEnvironment: LockEnvironment | undefined,
): Promise<WizardSignals["lock"]> {
  const readScope = async (scope: "global" | "project") => {
    try {
      return await readInstallState(scope, lockEnvironment);
    } catch {
      return {
        gatewayVersion: "",
        plugins: {},
        scope,
        version: LOCKFILE_VERSION,
      };
    }
  };
  if (options.global || options.project) {
    return readScope(resolveScope(options));
  }
  const [globalLock, projectLock] = await Promise.all([readScope("global"), readScope("project")]);
  return mergeLockEntries(globalLock, projectLock.plugins);
}

/** A partial checkout cannot supply a whole managed bundle. */
function hasBundleSource(root: string | null, skills: string[]): boolean {
  return (
    root !== null &&
    skills.length > 0 &&
    skills.every((name) => existsSync(join(root, "skills", name, "SKILL.md")))
  );
}

/**
 * Build a flat plugin checklist for interactive install.
 */
export async function buildPluginChecklist(
  bundles: {
    groups: Record<string, { id?: string; name: string; description: string; skills: string[] }>;
  },
  vendors: { vendors: Array<{ id: string; repo: string; displayRef?: unknown }> },
  signals:
    | WizardSignals
    | {
        driftedVendors?: Set<string>;
        driftedSkills?: Set<string>;
        lock?: { plugins?: Record<string, import("./lockfile.ts").PluginLockEntry> };
      } = {},
  {
    sourceRoot = findCatalogSourceRoot(),
    unmanaged = false,
  }: { sourceRoot?: string | null; unmanaged?: boolean } = {},
): Promise<{ value: string; label: string }[]> {
  const driftedVendors = signals.driftedVendors ?? new Set();
  const markers = buildPluginMarkers(signals);
  const vendorById = new Map(vendors.vendors.map((vendor) => [vendor.id, vendor]));

  const options: { value: string; label: string }[] = Object.entries(bundles.groups)
    .filter(([, group]) => unmanaged || hasBundleSource(sourceRoot, group.skills))
    .map(([pluginId, group]) => {
      const count = group.skills.length;
      const skillLabel = count === 1 ? "skill" : "skills";
      return {
        value: pluginId,
        label: `${group.name} (${pluginId}) — ${group.description} (${count} ${skillLabel})${markers.get(pluginId) ?? ""}`,
      };
    });
  const baked = await loadBakedPlugins();
  for (const plugin of baked.plugins) {
    if (!unmanaged && !hasBundleSource(plugin.pluginRoot, plugin.skills)) {
      continue;
    }
    const count = plugin.skills.length;
    const skillLabel = count === 1 ? "skill" : "skills";
    const drift = driftedVendors.has(plugin.vendor) ? VENDOR_DRIFT_SUFFIX : "";
    const vendor = vendorById.get(plugin.vendor);
    const pin = vendor ? vendorDisplayLabel(vendor) : plugin.vendor;
    options.push({
      value: plugin.id,
      label:
        `${plugin.id} — ${plugin.description} (${count} ${skillLabel}) ` +
        `[${pin}]${drift}${markers.get(plugin.id) ?? ""}`,
    });
  }
  return options;
}

/**
 * Status suffixes keyed by plugin id.
 */
function buildPluginMarkers(signals: {
  lock?: { plugins?: Record<string, import("./lockfile.ts").PluginLockEntry> };
  driftedSkills?: Set<string>;
}): Map<string, string> {
  const markers: Map<string, string> = new Map();
  for (const [pluginId, entry] of Object.entries(signals.lock?.plugins ?? {})) {
    markers.set(
      pluginId,
      formatSkillStatusSuffix({
        entry,
        drifted: signals.driftedSkills?.has(pluginId) ?? false,
      }),
    );
  }
  return markers;
}

/**
 * Split checklist values into first-party plugin ids and vendor ids.
 */
export function partitionPluginSelection(selected: string[]): InstallCart {
  const cart: InstallCart = { firstParty: [], vendors: [] };
  for (const value of selected) {
    if (value.startsWith("vendor:")) {
      cart.vendors.push(value.slice("vendor:".length));
    } else {
      cart.firstParty.push(value);
    }
  }
  return cart;
}

/**
 * Consumer-facing catalog pin for a vendor (never a SHA).
 */
export function vendorDisplayLabel(vendor: { repo: string; displayRef?: unknown }): string {
  const displayRef = typeof vendor.displayRef === "string" ? vendor.displayRef : undefined;
  const pin = displayRef?.trim() || "latest";
  return `${vendor.repo} @ ${pin}`;
}

/**
 * Count plugins currently in the cart.
 */
export function cartPluginCount(cart: InstallCart): number {
  return cart.firstParty.length + cart.vendors.length;
}

/**
 * Convert a plugin cart into install batches (first-party first).
 */
export async function batchesFromCart(cart: InstallCart): Promise<InstallBatch[]> {
  const catalog = await loadInstallCatalog();

  const batches: InstallBatch[] = [];
  for (const pluginId of cart.firstParty) {
    batches.push(batchFromPluginId(pluginId, catalog));
  }
  for (const vendorId of cart.vendors) {
    batches.push(...batchesForVendor(vendorId, catalog));
  }
  return batches;
}

/**
 * Build install batches from CLI plugin flags.
 *
 * `--bundle` and `--skill` name first-party or baked plugin ids. `--vendor`
 * installs each baked slice for that vendor as a separate bundle.
 */
export async function batchesFromCliOptions(options: {
  bundle: string | null;
  skills: string[];
  vendor: string | null;
}): Promise<InstallBatch[]> {
  if (options.vendor && (options.bundle || options.skills.length > 0)) {
    throw new Error("Vendor installs include whole bundles. Omit --bundle and --skill");
  }
  const catalog = await loadInstallCatalog();
  if (options.vendor) {
    return batchesForVendor(options.vendor, catalog);
  }
  if (options.bundle && options.skills.length > 0) {
    throw new Error("Choose either --bundle or its alias --skill, not both");
  }
  const pluginIds = options.bundle ? [options.bundle] : options.skills;
  if (pluginIds.length === 0) {
    throw new Error("Select a bundle with --bundle <id> (alias --skill <id>)");
  }
  return pluginIds.map((pluginId) => batchFromPluginId(pluginId, catalog));
}

/**
 * Shared first-party + baked-plugin lookup used by cart and CLI expansion.
 */
async function loadInstallCatalog(): Promise<{
  bundles: Awaited<ReturnType<typeof loadBundles>>;
  bakedById: Map<string, import("./catalog.ts").BakedPlugin>;
  bakedByVendor: Map<string, import("./catalog.ts").BakedPlugin[]>;
  vendorIds: Set<string>;
  vendors: VendorRecord[];
}> {
  const [bundles, baked, vendors] = await Promise.all([
    loadBundles(),
    loadBakedPlugins(),
    loadVendors(),
  ]);

  const bakedById: Map<string, import("./catalog.ts").BakedPlugin> = new Map();

  const bakedByVendor: Map<string, import("./catalog.ts").BakedPlugin[]> = new Map();
  for (const plugin of baked.plugins) {
    bakedById.set(plugin.id, plugin);
    const existing = bakedByVendor.get(plugin.vendor) ?? [];
    existing.push(plugin);
    bakedByVendor.set(plugin.vendor, existing);
  }
  return {
    bundles,
    bakedById,
    bakedByVendor,
    vendorIds: new Set(vendors.vendors.map((vendor) => vendor.id)),
    vendors: vendors.vendors,
  };
}

/**
 * Resolve one catalog plugin id to an install batch.
 */
function batchFromPluginId(
  pluginId: string,
  catalog: Awaited<ReturnType<typeof loadInstallCatalog>>,
): InstallBatch {
  if (Object.hasOwn(catalog.bundles.groups, pluginId)) {
    const bundle = catalog.bundles.groups[pluginId]!;
    return { pluginId, vendor: null, skills: [...bundle.skills] };
  }
  const baked = catalog.bakedById.get(pluginId);
  if (baked) {
    return { pluginId, vendor: baked.vendor, skills: [...baked.skills] };
  }
  throw new Error(
    retiredPluginMessage(catalog.vendors, pluginId) ??
      unknownBundleMessage(pluginId, catalog.bundles),
  );
}

/**
 * Expand ``--vendor`` into one batch per baked plugin slice.
 */
function batchesForVendor(
  vendorId: string,
  catalog: Awaited<ReturnType<typeof loadInstallCatalog>>,
): InstallBatch[] {
  if (!catalog.vendorIds.has(vendorId)) {
    throw new Error(`Unknown vendor: ${vendorId}`);
  }
  const plugins = catalog.bakedByVendor.get(vendorId) ?? [];
  if (plugins.length === 0) {
    throw new Error(`Vendor ${vendorId} has no baked plugins`);
  }
  return plugins.map((plugin) => ({
    pluginId: plugin.id,
    vendor: plugin.vendor,
    skills: [...plugin.skills],
  }));
}

/**
 * Derive a runtime category key from a vendor skill path (no hand-crafted maps).
 *
 * Matching follows the baker's skillRoots segment rules as used by the runtime
 * picker: each root segment may be a literal or a full-segment ``*`` wildcard
 * (other glob metacharacters are compared as literals). Wildcard captures become
 * the group (for example plugins slash-star slash skills maps to the plugin
 * folder). Literal roots use the first path segment under the root when the
 * skill is nested (skills/engineering/tdd maps to engineering); skills sitting
 * directly under the root stay uncategorized.
 */
export function vendorSkillGroupKey(skillPath: string, skillRoots: string[]): string | null {
  const skillParts = posixParts(skillPath);
  for (const skillRoot of skillRoots) {
    const rootParts = posixParts(skillRoot);
    if (rootParts.length === 0 || skillParts.length <= rootParts.length) {
      continue;
    }

    const wildcards: string[] = [];
    let matched = true;
    for (let index = 0; index < rootParts.length; index += 1) {
      const rootPart = rootParts[index]!;
      const skillPart = skillParts[index]!;
      if (!posixPartMatches({ skillPart, pattern: rootPart })) {
        matched = false;
        break;
      }
      if (rootPart === "*") {
        wildcards.push(skillPart!);
      }
    }
    if (!matched) {
      continue;
    }
    if (wildcards.length > 0) {
      return wildcards.join("/");
    }
    const relative = skillParts.slice(rootParts.length);
    if (relative.length >= 2) {
      return relative[0]!;
    }
    return null;
  }
  return null;
}

/**
 * Build vendor skill picker options, grouped when path categories exist.
 *
 * Uses `groupMultiselect` shape when two or more headings would appear (multiple
 * named groups, or one named group plus uncategorized). Otherwise returns a
 * flat multiselect option list.
 */
export function buildVendorSkillPicker(
  skills: Array<{ name: string; path: string }>,
  skillRoots: string[],
  markers: Map<string, string> = new Map(),
):
  | { mode: "grouped"; options: Record<string, { value: string; label: string }[]> }
  | { mode: "flat"; options: { value: string; label: string }[] } {
  const named: Map<string, { value: string; label: string }[]> = new Map();

  const other: { value: string; label: string }[] = [];
  const toOption = (skill: { name: string }) => ({
    value: skill.name,
    label: `${skill.name}${markers.get(skill.name) ?? ""}`,
  });

  for (const skill of skills) {
    const option = toOption(skill);
    const key = vendorSkillGroupKey(skill.path, skillRoots);
    if (key === null) {
      other.push(option);
      continue;
    }
    const existing = named.get(key);
    if (existing) {
      existing.push(option);
    } else {
      named.set(key, [option]);
    }
  }

  const namedKeys = [...named.keys()].sort((left, right) => {
    if (left < right) {
      return -1;
    }
    if (left > right) {
      return 1;
    }
    return 0;
  });
  if (namedKeys.length === 0 || (namedKeys.length === 1 && other.length === 0)) {
    return {
      mode: "flat",
      options: skills.map(toOption),
    };
  }

  const options: Record<string, { value: string; label: string }[]> = {};

  const usedHeadings: Set<string> = new Set(other.length > 0 ? ["Other"] : []);
  for (const key of namedKeys) {
    const heading = uniqueVendorGroupHeading({
      preferred: formatVendorGroupHeading(key),
      fallbackKey: key,
      used: usedHeadings,
    });
    options[heading] = named.get(key) ?? [];
  }
  if (other.length > 0) {
    options.Other = other;
  }
  return { mode: "grouped", options };
}

/**
 * Title-case a path-derived group key for Clack headings.
 */
export function formatVendorGroupHeading(key: string): string {
  return key
    .split(/[-_/]/)
    .filter((part) => part.length > 0)
    .map((part) => part.charAt(0).toUpperCase() + part.slice(1))
    .join(" ");
}

/**
 * Pick a Clack group heading that does not collide with an existing one.
 *
 * Reserves ``Other`` for uncategorized skills when that bucket is present.
 */
function uniqueVendorGroupHeading({
  preferred,
  fallbackKey,
  used,
}: {
  preferred: string;
  fallbackKey: string;
  used: Set<string>;
}): string {
  let heading = preferred;
  if (used.has(heading)) {
    heading = `${preferred} (${fallbackKey})`;
  }
  let suffix = 2;
  while (used.has(heading)) {
    heading = `${preferred} (${fallbackKey} ${suffix})`;
    suffix += 1;
  }
  used.add(heading);
  return heading;
}

/**
 * Split a POSIX path into non-empty segments.
 */
function posixParts(path: string): string[] {
  return path.split("/").filter((part) => part.length > 0);
}

/**
 * Match one path segment against a skillRoots segment.
 *
 * Only full-segment ``*`` wildcards are supported (matches the registry usage
 * today). Other glob metacharacters are compared as literals.
 */
function posixPartMatches({ skillPart, pattern }: { skillPart: string; pattern: string }): boolean {
  return pattern === "*" || skillPart === pattern;
}

/**
 * Abort when Clack reports cancel (Ctrl+C / escape).
 */
async function cancelable<T>(
  ui: ReturnType<typeof createClackUi>,
  valuePromise: Promise<T>,
): Promise<Exclude<T, symbol>> {
  const value = await valuePromise;
  if (ui.isCancel(value)) {
    throw new Error("Install cancelled");
  }
  return value as Exclude<T, symbol>;
}

/**
 * Install a first-party bundle or SHA-pinned vendor skill.
 */
export async function install(
  options: {
    agents: string[];
    bundle: string | null;
    copy: boolean;
    global: boolean;
    onConflict: string | null;
    project: boolean;
    projector?: "native" | "explode" | null;
    /**
     * Explicit delivery mode (`--mode`, or a mapped `--projector`). It must
     * match the scope, and it is persisted per host in the consumer profile.
     */
    mode?: Mode | null;
    /** `--allow-marker-block`: shared single files may get a managed block. */
    allowMarkerBlock?: boolean;
    skills: string[];
    unmanaged?: boolean;
    vendor: string | null;
    yes: boolean;
    /** Generations whose preimages stay available to `rollback` (default 1). */
    keepGenerations?: number | null;
  },
  run: (args: string[]) => Promise<void> = runSkills,
  now: () => Date = () => new Date(),
  lockEnvironment: LockEnvironment | null = {},
  extras: {
    /** Host CLI runner; `options.cwd` is a project registration's recorded root. */
    exec?: import("./adapters/shared/native-cli.ts").ExecFn;
    /** Compose and report the adapter plans instead of applying them. */
    /**
     * Compose and report instead of applying: receives the adapter plans, or,
     * for `--unmanaged`, the skills CLI arguments that would run (never run).
     */
    dryRun?: (plans: AdapterPlan[], handoff?: string[]) => void;
    hostCapabilities?: Record<string, "native" | "explode">;
    /** Op-index injectors and lock wait for the install transaction. */
    journal?: JournalHooks;
    prompt?: (agent: string) => Promise<"native" | "explode">;
    remove?: typeof rm;
    sourceRoot?: string | null;
    sourceSkills?: Record<string, string>;
    /**
     * Kept capabilities of other roles (instruction, specialist, workflow)
     * with local sources, delivered beside the skills through their role
     * projections. Artifact delivery (#386) supplies these. Present (even
     * empty), it is the package's complete role inventory: every requested
     * host is planned, so new roles land, unsupported ones are rejected and
     * dropped ones retire. Omitted, installed role entries are left as is.
     */
    roleItems?: KeptItem[];
    storeRoot?: string;
    warn?: (message: string) => void;
    /** Reads the project's repository (`repo-materialize`); injectable for tests. */
    git?: GitRunner;
    /** Consumer profile path; defaults to the engine's location under the home. */
    profilePath?: string;
    policyInputs?: PolicyInputs;
  } = {},
): Promise<{ alreadyPresent: number; installed: number; repaired: number }> {
  lockEnvironment = lockEnvironment ?? {};
  extras = extras ?? {};
  if (options.mode) {
    // An explicit mode decides the projector lanes; the scope check follows
    // once the scope is resolved, and never changes the scope.
    options = { ...options, projector: projectorFor(options.mode) };
  }
  if (options.onConflict && options.onConflict !== "overwrite") {
    throw new Error(
      `--on-conflict=${options.onConflict} is unsupported: upstream skills CLI has no conflict policy. Omit the flag, use overwrite, or remove the existing skill first.`,
    );
  }
  const env = {
    cwd: lockEnvironment.cwd ?? process.cwd(),
    home: lockEnvironment.home ?? homedir(),
  };
  const profilePath =
    extras.profilePath ??
    extras.policyInputs?.profilePath ??
    defaultProfilePath(extras.policyInputs?.env ?? process.env, env.home);
  const policy = await loadPolicy({ ...extras.policyInputs, ...env, profilePath });
  requireUnsignedCatalogAllowed(policy);
  requireTransport(policy, options.unmanaged ? "git" : "file");
  const markerFor = (agent: string) => detectPolicyMarkers(agent, extras.policyInputs?.env);
  const deliveryScope = scopeFromState(resolveScope(options));
  await preflightInstall([options], lockEnvironment);
  for (const agent of options.agents) {
    const requested = options.projector
      ? modeFromProjector(options.projector, deliveryScope)
      : undefined;
    const markers = markerFor(agent);
    if (policy.modes.has(agent) || markers.removes.length) {
      requireMode(
        policy,
        agent,
        deliveryScope,
        extras.hostCapabilities?.[agent] ?? "native",
        markers,
        requested,
      );
      // An explicit choice can narrow a probe, never enable a blocked route.
      if (requested === "native-plugin" && !extras.hostCapabilities?.[agent]) {
        const capability = extras.dryRun
          ? (await cachedCapabilities([agent], undefined, {}, env.home))[agent]
          : (
              await ensureHostCapability(agent, {
                ...env,
                exec: extras.exec,
                prompt: extras.prompt,
                yes: options.yes,
                policyInputs: extras.policyInputs,
                scope: resolveScope(options),
              })
            ).capability;
        requireMode(policy, agent, deliveryScope, capability ?? "explode", markers, requested);
      }
    }
  }
  let source;
  let selectedOptions = options;
  let vendor: Awaited<ReturnType<typeof loadVendors>>["vendors"][number] | undefined;

  let bakedPlugin: import("./catalog.ts").BakedPlugin | null = null;
  if (options.vendor) {
    const vendors = await loadVendors();
    vendor = vendors.vendors.find((item) => item.id === options.vendor);
    if (!vendor) {
      throw new Error(`Unknown vendor: ${options.vendor}`);
    }
    const pluginIdHint = options.bundle;
    if (!pluginIdHint) {
      throw new Error(
        `Vendor ${vendor.id} installs require a baked bundle ID. Use --bundle or --vendor`,
      );
    }
    bakedPlugin = await loadBakedPlugin(pluginIdHint);
    if (!bakedPlugin || bakedPlugin.vendor !== vendor.id) {
      throw new Error(
        retiredPluginMessage(vendors.vendors, pluginIdHint, vendor.id) ??
          `Unknown bundle for vendor ${vendor.id}: ${pluginIdHint}`,
      );
    }
    const catalogSkills = bakedPlugin.skills;
    if (options.skills.length === 0) {
      selectedOptions = { ...options, skills: catalogSkills };
    } else {
      const unknownSkill = options.skills.find((skillName) => !catalogSkills.includes(skillName));
      if (unknownSkill) {
        throw new Error(`Unknown skill for vendor ${vendor.id}: ${unknownSkill}`);
      }
      const requested = new Set(options.skills);
      if (
        requested.size !== catalogSkills.length ||
        catalogSkills.some((name) => !requested.has(name))
      ) {
        throw new Error("Vendor installs include whole bundles. Omit --bundle and --skill");
      }
    }
    source = `${vendor.repo}@${vendor.sha}`;
  } else {
    if (options.bundle && options.skills.length === 0) {
      bakedPlugin = await loadBakedPlugin(options.bundle);
      if (bakedPlugin) {
        const vendors = await loadVendors();
        vendor = vendors.vendors.find((item) => item.id === bakedPlugin!.vendor);
        if (!vendor) {
          throw new Error(`Unknown vendor: ${bakedPlugin.vendor}`);
        }
        selectedOptions = { ...options, skills: bakedPlugin.skills };
        source = `${vendor.repo}@${vendor.sha}`;
      } else {
        const bundles = await loadBundles();
        if (!Object.hasOwn(bundles.groups, options.bundle)) {
          throw new Error(
            retiredPluginMessage((await loadVendors()).vendors, options.bundle) ??
              unknownBundleMessage(options.bundle, bundles),
          );
        }
        selectedOptions = {
          ...options,
          skills: bundles.groups[options.bundle]!.skills,
        };
        const packageVersion = getPackageVersion();
        source = `lgtm-hq/ai-skills@v${packageVersion}`;
      }
    } else {
      const packageVersion = getPackageVersion();
      source = `lgtm-hq/ai-skills@v${packageVersion}`;
    }
  }
  // Origin and lineage always apply; roles only for what is requested: the
  // package's skills (when it has any) and each role item.
  checkCatalogPackage(policy, vendor?.repo ?? "lgtm-hq/ai-skills", [
    ...(selectedOptions.skills.length > 0 ? ["skill"] : []),
    ...(extras.roleItems ?? [])
      .filter((item) => !isConfig(item.role) || !item.index || options.unmanaged)
      .map((item) => item.role),
  ]);
  const scope = resolveScope(selectedOptions);
  const scopedOptions = {
    ...selectedOptions,
    global: scope === "global",
    project: scope === "project",
  };
  if (scopedOptions.mode) {
    const reason = modeScopeGate(scopedOptions.mode, scopeFromState(scope));
    if (reason) {
      throw new Error(
        `--mode ${scopedOptions.mode} cannot deliver to ${scopeFromState(scope)} scope: ${reason}`,
      );
    }
  }
  if (scopedOptions.unmanaged) {
    const targets = scopedOptions.agents.length ? scopedOptions.agents : hostIds();
    if (
      policy.modes.size ||
      policy.roles ||
      policy.vendorAllows.length ||
      policy.vendorDenies.length ||
      policy.transports ||
      targets.some((agent) => markerFor(agent).removes.length)
    ) {
      throw new Error("policy-blocked: unmanaged delivery cannot enforce policy");
    }
    if (extras.dryRun) {
      // A dry run never executes anything, including the unmanaged handoff.
      extras.dryRun([], buildSkillsArguments(scopedOptions, source));
      return { alreadyPresent: 0, installed: 0, repaired: 0 };
    }
    return handOffUnmanaged(scopedOptions, source, run, extras.warn);
  }
  if (scopedOptions.agents.length === 0) {
    throw new Error(
      "Agent detection hands off to the upstream skills CLI, which is unmanaged. " +
        "Name agents with -a/--agent, or pass --unmanaged for an unmanaged handoff.",
    );
  }

  const warn = extras.warn ?? ((message: string) => console.warn(message));
  const environment = lockEnvironment;

  const proceed = async (
    lock: import("./lockfile.ts").GatewayLock,
    session: StateSession | null,
    receipt: Receipt | null,
  ): Promise<{ alreadyPresent: number; installed: number; repaired: number }> => {
    const pluginId = resolvePluginId(scopedOptions, vendor);
    // The project root this session validated, pinned once for host commands.
    const pinnedRoot =
      session && scope === "project" ? await pinnedExecRoot(session.root) : undefined;
    const existing = lock.plugins[pluginId];
    // The repository policy is read first: an install is only current when
    // its output already has the form the policy asks for.
    const projectRepo = scope === "project" ? await readRepoContext(env.cwd, extras.git) : null;
    if (existing && scopedOptions.projector !== PROJECTOR_EXPLODE) {
      // Recheck under the lock: the state may have changed since the read-only pass.
      await assertDeliverableRecords(lock.plugins, [pluginId], scopedOptions.agents, deliveryScope);
    }
    for (const agent of scopedOptions.agents) {
      if (!scopedOptions.projector && existing?.agents[agent]) {
        const locked = agentProjector(existing, agent);
        requireMode(
          policy,
          agent,
          deliveryScope,
          locked,
          markerFor(agent),
          modeFromProjector(locked, deliveryScope),
        );
      }
    }
    const current = await agentsNeedingInstall(
      existing,
      scopedOptions.agents,
      scopedOptions.skills,
      environment,
      scopedOptions.projector,
      (agent, skill) => receipt?.aliases[aliasKey(pluginId, agent, "skill", skill)] ?? skill,
    );
    // Committed output must be copies: links left from excluded output (or a
    // policy switch) are moved to copies by reinstalling those hosts.
    // So must copies an earlier excluded install hid: while the managed block
    // still lists them they are not committable, and the reinstall releases
    // those patterns (or refuses when another worktree still needs them).
    const linked =
      projectRepo?.output === "committed" && existing
        ? [
            ...(await agentsWithLinkedOutput(existing, scopedOptions.agents)),
            ...(await agentsWithExcludedOutput(existing, scopedOptions.agents, projectRepo)),
          ]
        : [];
    // A role inventory is judged on every requested host: skill freshness
    // says nothing about whether its roles are delivered, supported or retired.
    const roleHosts = extras.roleItems === undefined ? [] : scopedOptions.agents;
    const agentsToInstall = [...new Set([...current, ...linked, ...roleHosts])].filter((agent) =>
      scopedOptions.agents.includes(agent),
    );
    const alreadyPresent = scopedOptions.agents.length - agentsToInstall.length;
    const repaired = existing
      ? agentsToInstall.filter((agent) => isRepairInstall(existing, agent, scopedOptions)).length
      : 0;
    const installed = agentsToInstall.length - repaired;
    if (agentsToInstall.length === 0 && !extras.dryRun) {
      return { alreadyPresent, installed, repaired };
    }
    // A host's persisted profile mode sits between its locked record and
    // doctor: it picks native or file delivery, and the scope picks the file mode.
    const profileProjectors =
      vendor || scopedOptions.projector
        ? {}
        : await profileProjectorsFor(agentsToInstall, existing, profilePath);
    // A profile preference cannot supply evidence of native support. A host
    // with no native route at this scope is never probed: its file mode is
    // the only candidate, whatever the probe would say (#584).
    const probed = agentsToInstall.filter(
      (agent) =>
        !nativeScopeRejection(agent, deliveryScope) &&
        (!profileProjectors[agent] ||
          policy.modes.has(agent) ||
          profileProjectors[agent] === "native"),
    );
    const doctorCapabilities =
      vendor || scopedOptions.projector
        ? {}
        : extras.dryRun
          ? await cachedCapabilities(probed, existing, extras.hostCapabilities, env.home)
          : await resolveDoctorCapabilities(probed, existing, {
              cwd: environment.cwd,
              exec: extras.exec,
              home: environment.home,
              hostCapabilities: extras.hostCapabilities,
              prompt: extras.prompt,
              policyInputs: extras.policyInputs,
              scope,
              yes: scopedOptions.yes,
            });
    for (const agent of agentsToInstall) {
      if (vendor || scopedOptions.projector || existing?.agents[agent]) continue;
      const capability = doctorCapabilities[agent] ?? resolveProjector(agent);
      const preferred = profileProjectors[agent];
      const markers = markerFor(agent);
      const selected =
        preferred &&
        candidateModes(policy, agent, deliveryScope, capability, markers).includes(
          modeFromProjector(preferred, deliveryScope),
        )
          ? modeFromProjector(preferred, deliveryScope)
          : requireMode(policy, agent, deliveryScope, capability, markers);
      doctorCapabilities[agent] = projectorFor(selected);
    }
    const lanes = partitionProjectorLanes(
      agentsToInstall,
      scopedOptions.projector,
      Boolean(vendor),
      existing,
      doctorCapabilities,
    );
    const catalogRoot =
      extras.sourceRoot !== undefined
        ? extras.sourceRoot
        : findCatalogSourceRoot(environment.cwd ?? process.cwd());
    // Native lanes need a local source; without one they fall back to explode
    // unless native was explicit or is locked (then the install refuses).
    const nativeSources = vendor
      ? null
      : resolveExplodeSourceSkills(scopedOptions.skills, extras, catalogRoot);
    for (const lane of [lanes.treeNative, lanes.cliNative]) {
      if (lane.length === 0 || (lane === lanes.treeNative ? catalogRoot : nativeSources)) {
        continue;
      }
      const lockedNative = lane.some(
        (agent) =>
          Boolean(existing?.agents?.[agent]) &&
          agentProjector(existing!, agent) === PROJECTOR_NATIVE,
      );
      if (scopedOptions.projector === PROJECTOR_NATIVE || lockedNative) {
        throw new Error(
          lane === lanes.treeNative
            ? "Native Cursor projector requires a catalog checkout (skills/ + " +
                ".claude-plugin/marketplace.json). Use --projector explode, or run from the " +
                "ai-skills repository."
            : `Native ${lane.join(", ")} install requires a locally rendered artifact (a catalog ` +
                "checkout with skills/); the remote marketplace is never used. Use --projector " +
                "explode, or run from the ai-skills repository.",
        );
      }
      lanes.explode.push(...lane);
      lane.length = 0;
    }
    // A missing local native source can trigger a file fallback. Check the
    // resulting lanes as well, so a native-only policy cannot be bypassed.
    for (const agent of lanes.explode) {
      requireMode(policy, agent, deliveryScope, "explode", markerFor(agent));
    }
    const explodeSources =
      lanes.explode.length === 0
        ? null
        : resolveExplodeSourceSkills(
            scopedOptions.skills,
            extras,
            bakedPlugin ? bakedPlugin.pluginRoot : vendor ? null : catalogRoot,
          );
    if (lanes.explode.length > 0 && !explodeSources) {
      if (bakedPlugin) {
        throw new Error(`Baked plugin "${bakedPlugin.id}" cannot install via the skills CLI`);
      }
      throw new Error(unmanagedRequiredMessage(pluginId));
    }
    // Project-scope file delivery is repo-materialize: read the repository
    // (tracked paths, exclude file, its ai-skills.yaml policy) before planning.
    const repo = lanes.explode.length > 0 ? projectRepo : null;
    const composition: InstallComposition = {
      policy,
      configRules: [...(policy.configRules ?? []), ...(await readConfigRules(profilePath))],
      allowMarkerBlock: Boolean(scopedOptions.allowMarkerBlock),
      // Accepted semantic losses come from the repository's committed answers.
      projection: projectRepo?.projection ?? [],
      ...(extras.roleItems === undefined ? {} : { items: extras.roleItems }),
      publisher: vendor?.id ?? "lgtm-hq",
      receipt,
      repo,
      copy: scopedOptions.copy,
      description: await pluginDescription(pluginId, vendor, bakedPlugin),
      destRoots: allAgentSkillRoots(scope, environment, lock),
      env,
      existing,
      lanes,
      pluginId,
      retainStoreSkills: [...otherPluginSkillNames(lock, pluginId)],
      scope,
      skills: scopedOptions.skills,
      sources: { explode: explodeSources, native: nativeSources },
      storeRoot: extras.storeRoot ?? defaultStoreRoot(scope, environment),
      version: bakedPlugin?.version ?? vendor?.sha ?? getPackageVersion(),
      ...(pinnedRoot ? { projectRoot: pinnedRoot } : {}),
      marketplaceAdds: await readMarketplaceAdds(scope, environment, warn),
    };
    const plans = await composeInstallPlans(composition);
    if (extras.dryRun || !session) {
      extras.dryRun?.(plans);
      return { alreadyPresent, installed, repaired };
    }
    await assertPlansInsideRoots(plans);
    for (const note of plans.flatMap((plan) => plan.notes)) {
      warn(note);
    }
    const entries = createLockEntries(
      { ...scopedOptions, agents: agentsToInstall },
      vendor,
      now,
      environment,
      pluginId,
      existing,
      new Set(lanes.explode),
      ownedByAgent(plans),
      bakedPlugin,
      roleHostsOf(plans),
      registrationsOf(plans),
    );
    if (Object.keys(entries).length === 0) {
      return { alreadyPresent: 0, installed: 0, repaired: 0 };
    }
    for (const effect of irreversibleEffects(plans)) {
      warn(`note: ${effect} is not undone by rollback`);
    }
    const verifyHidden = hiddenOutputCheck(repo, extras.git);
    try {
      await session.transact({
        hooks: extras.journal,
        keepGenerations: scopedOptions.keepGenerations,
        kind: "install",
        next: {
          artifactDigest: session.receipt?.artifactDigest ?? null,
          fingerprints: {
            // Adapters this transaction did not plan keep their recorded fingerprints.
            adapters: { ...session.receipt?.fingerprints.adapters, ...adapterFingerprints(plans) },
            policy: policy.fingerprint,
          },
          ...receiptDelivery(session.receipt, plans),
          plugins: stampDelivery(mergeLockEntries(lock, entries).plugins, scope),
        },
        ops: planOps(plans),
        // Excluded output must really be hidden: a `.gitignore` negation can
        // override the exclude file, so check git's view before committing.
        ...(verifyHidden ? { verify: verifyHidden } : {}),
      });
    } catch (error) {
      if (error instanceof PlanApplyError) {
        throw new Error(`Install rolled back: ${error.message}`);
      }
      throw error;
    }
    await removeSupersededProjections({
      agents: agentsToInstall,
      doctorCapabilities,
      existing,
      extras,
      lockEnvironment: environment,
      pluginId,
      // The project root this session validated, never resolved again.
      ...(pinnedRoot ? { projectRoot: pinnedRoot } : {}),
      projectorOverride: scopedOptions.projector,
      scope,
      vendor: Boolean(vendor),
    });
    return { alreadyPresent, installed, repaired };
  };
  if (extras.dryRun) {
    // A dry run never takes the lock, recovers or writes, but it plans against
    // the same receipt (ownership, aliases, blocks) the install would.
    return proceed(
      await readInstallState(scope, lockEnvironment),
      null,
      await readReceipt(scope, lockEnvironment),
    );
  }
  const counts = await withStateSession(
    {
      env: lockEnvironment,
      hooks: extras.exec ? { exec: extras.exec } : {},
      ...(extras.journal?.lockWaitMs === undefined
        ? {}
        : { lockWaitMs: extras.journal.lockWaitMs }),
      report: warn,
      scope,
    },
    (session) => proceed(session.view, session, session.receipt),
  );
  if (scopedOptions.mode) {
    // The explicit choice becomes the mode of every requested host, including
    // hosts that were already installed and needed no change.
    try {
      await writeProfileModes(
        profilePath,
        Object.fromEntries(scopedOptions.agents.map((agent) => [agent, scopedOptions.mode!])),
      );
    } catch (error) {
      warn(
        `installed, but could not record the delivery mode in ${profilePath}: ` +
          (error instanceof Error ? error.message : String(error)),
      );
    }
  }
  return counts;
}

/**
 * Read-only pass (#584): every selected host of every batch, and every
 * locked record a batch would deliver again, is judged before any host
 * probe, doctor cache, state lock, recovery or write. A multi-bundle
 * install runs it for all batches before the first one executes; each
 * install runs it again for its own batch, and once more under its lock.
 *
 * @throws {Error} With the first refusal and its migration steps.
 */
export async function preflightInstall(
  batches: ReadonlyArray<{
    agents: string[];
    bundle: string | null;
    global: boolean;
    mode?: Mode | null;
    project: boolean;
    projector?: "native" | "explode" | null;
    skills: string[];
    unmanaged?: boolean;
    vendor: string | null;
  }>,
  lockEnvironment: LockEnvironment | null = {},
): Promise<void> {
  const states = new Map<string, Promise<import("./lockfile.ts").GatewayLock>>();
  for (const batch of batches) {
    const projector = batch.mode ? projectorFor(batch.mode) : batch.projector;
    const scope = resolveScope(batch);
    const deliveryScope = scopeFromState(scope);
    if (projector === PROJECTOR_NATIVE) {
      for (const agent of batch.agents) {
        assertNativeScope(agent, deliveryScope);
      }
    }
    if (batch.unmanaged || projector === PROJECTOR_EXPLODE) {
      continue;
    }
    if (!states.has(scope)) {
      states.set(scope, readInstallState(scope, lockEnvironment ?? {}));
    }
    await assertDeliverableRecords(
      (await states.get(scope)!).plugins,
      [batch.bundle ?? batch.vendor ?? batch.skills[0] ?? "plugin"],
      batch.agents,
      deliveryScope,
    );
  }
}

/**
 * Agents whose recorded file output still includes a symlinked destination.
 */
async function agentsWithLinkedOutput(
  existing: import("./lockfile.ts").PluginLockEntry,
  agents: string[],
): Promise<string[]> {
  const linked: string[] = [];
  for (const agent of agents) {
    const install = existing.agents[agent];
    if (
      !install ||
      install.root.startsWith("cli:") ||
      agentProjector(existing, agent) !== "explode"
    ) {
      continue;
    }
    for (const name of skillNamesFromFiles(install.files)) {
      const info = await lstat(join(install.root, name)).catch(() => null);
      if (info?.isSymbolicLink()) {
        linked.push(agent);
        break;
      }
    }
  }
  return linked;
}

/**
 * Agents whose recorded destinations the repository's managed exclude block
 * still lists (output an earlier excluded install hid).
 */
async function agentsWithExcludedOutput(
  existing: import("./lockfile.ts").PluginLockEntry,
  agents: string[],
  repo: import("./adapters/types.ts").RepoContext,
): Promise<string[]> {
  const listed = await managedExcludePaths(repo, nodeReadOnlyFs);
  if (listed.size === 0) {
    return [];
  }
  return agents.filter((agent) => {
    const install = existing.agents[agent];
    if (!install || install.root.startsWith("cli:")) {
      return false;
    }
    return [...skillNamesFromFiles(install.files)].some((name) => {
      const offset = relative(repo.top, join(install.root, name));
      return listed.has(offset.split(sep).join("/"));
    });
  });
}

/**
 * Projectors the consumer profile's `modes:` picks for agents without a
 * locked record. Native entries for hosts without a native route are ignored.
 *
 * @throws {Error} When the profile is malformed.
 */
async function profileProjectorsFor(
  agents: string[],
  existing: import("./lockfile.ts").PluginLockEntry | undefined,
  profilePath: string,
): Promise<Record<string, "native" | "explode">> {
  const modes = await readProfileModes(profilePath);
  const projectors: Record<string, "native" | "explode"> = {};
  for (const agent of agents) {
    const mode = modes[agent];
    if (!mode || existing?.agents?.[agent]) {
      continue;
    }
    const projector = projectorFor(mode);
    if (projector === PROJECTOR_NATIVE && nativeRoute(agent) === null) {
      continue;
    }
    projectors[agent] = projector;
  }
  return projectors;
}

/**
 * Hosts whose plans deliver or retire role entries: the package keeps a
 * record there even without skill files, so the receipt keeps the entries'
 * owner.
 */
function roleHostsOf(plans: AdapterPlan[]): Set<string> {
  return new Set(
    plans.flatMap((plan) =>
      plan.role !== "skill" &&
      (plan.ops.length > 0 || (plan.projections?.length ?? 0) > 0 || plan.notes.length > 0)
        ? [plan.host]
        : [],
    ),
  );
}

/**
 * Host registration each CLI lane's plan makes, keyed by host.
 */
function registrationsOf(plans: AdapterPlan[]): Record<string, CliRegistration> {
  return Object.fromEntries(
    plans.flatMap((plan) =>
      plan.role === "skill" && plan.registration ? [[plan.host, plan.registration]] : [],
    ),
  );
}

/**
 * Ownership each lane's plan establishes, keyed by host.
 */
function ownedByAgent(
  plans: AdapterPlan[],
): Record<string, { root: string; files: Record<string, string> }> {
  const owned: Record<string, { root: string; files: Record<string, string> }> = {};
  for (const plan of plans) {
    // Lock records track the skill tree; role entries are owned through the receipt.
    if (plan.owns && plan.role === "skill") {
      owned[plan.host] = plan.owns;
    }
  }
  return owned;
}

/**
 * Build lockfile entries for an installation that completed successfully.
 */
function createLockEntries(
  options: {
    agents: string[];
    bundle: string | null;
    projector?: "native" | "explode" | null;
    skills: string[];
    global: boolean;
    project: boolean;
    vendor: string | null;
  },
  vendor: { id: string; repo: string; sha: string } | undefined,
  now: () => Date,
  lockEnvironment: LockEnvironment = {},
  pluginId: string,
  existing: import("./lockfile.ts").PluginLockEntry | undefined,
  explodeLockAgents: Set<string>,
  owned: Record<string, { root: string; files: Record<string, string> }>,
  bakedPlugin: import("./catalog.ts").BakedPlugin | null = null,
  roleHosts: ReadonlySet<string> = new Set(),
  registrations: Record<string, CliRegistration> = {},
): Record<string, import("./lockfile.ts").PluginLockEntry> {
  lockEnvironment = lockEnvironment ?? {};
  const installedAt = now().toISOString();
  const scope = resolveScope(options);
  const packageVersion = getPackageVersion();
  const agents: Record<string, import("./lockfile.ts").AgentInstall> = {};
  const projectors: Record<string, "native" | "explode"> = {};
  for (const agent of options.agents) {
    const projector = explodeLockAgents.has(agent)
      ? PROJECTOR_EXPLODE
      : projectorForAgent(agent, options.projector, Boolean(vendor), existing);
    projectors[agent] = projector;
    const pluginsRoot = hostPluginsRoot(agent, {
      cwd: lockEnvironment.cwd ?? process.cwd(),
      home: lockEnvironment.home ?? homedir(),
      scope,
    });
    if (projector === PROJECTOR_NATIVE && pluginsRoot) {
      // Ownership comes from the plan, before anything is applied.
      agents[agent] = {
        files: ownedPluginTreeFiles(
          owned[agent]?.files ?? {},
          options.skills,
          // The plan's own writes: exactly the manifests this delivery created.
          Object.keys(owned[agent]?.files ?? {}),
        ),
        projector,
        root: owned[agent]?.root ?? join(pluginsRoot, pluginId),
      };
      continue;
    }
    if (projector === PROJECTOR_NATIVE) {
      // The registration the plan made: remove and rollback reuse it.
      const registration = registrations[agent];
      agents[agent] = {
        files: Object.fromEntries(options.skills.map((name) => [`${name}/SKILL.md`, ""])),
        projector,
        root: `cli:${agent}`,
        ...cliRecordFields(registration),
      };
      continue;
    }
    // Explode ownership is exactly what the plan claims (identical dests are
    // not claimed). A host that only receives roles still gets a record, so
    // the receipt keeps the owner of its role entries.
    const claimed = owned[agent]?.files;
    if ((claimed && Object.keys(claimed).length > 0) || roleHosts.has(agent)) {
      agents[agent] = {
        files: claimed ?? {},
        projector,
        root: agentSkillsRoot(scope, agent, lockEnvironment),
      };
    }
  }
  if (Object.keys(agents).length === 0) {
    return {};
  }
  const projectorValues = [...new Set(Object.values(projectors))];
  const entry: import("./lockfile.ts").PluginLockEntry = {
    agents,
    installedAt,
    projector:
      projectorValues.length === 1 && projectorValues[0] === PROJECTOR_NATIVE
        ? PROJECTOR_NATIVE
        : PROJECTOR_EXPLODE,
    repo: vendor?.repo ?? "lgtm-hq/ai-skills",
    sha: vendor?.sha ?? `v${packageVersion}`,
    skills: [...options.skills],
    vendor: vendor?.id ?? "lgtm-hq",
    version: bakedPlugin?.version ?? vendor?.sha ?? packageVersion,
  };
  return { [pluginId]: entry };
}

/**
 * Plugin id for this install: bundle id, vendor skill name, or first skill.
 */
function resolvePluginId(
  options: { bundle: string | null; skills: string[] },
  vendor: { id: string } | undefined,
): string {
  if (options.bundle) {
    return options.bundle;
  }
  if (vendor) {
    return vendor.id;
  }
  return options.skills[0] ?? "plugin";
}

/**
 * Agents that are missing, modified, or missing requested skills for an existing plugin.
 */
async function agentsNeedingInstall(
  existing: import("./lockfile.ts").PluginLockEntry | undefined,
  requestedAgents: string[],
  requestedSkills: string[],
  lockEnvironment?: LockEnvironment,
  projectorOverride?: "native" | "explode" | null,
  destinationOf: (agent: string, skill: string) => string = (_agent, skill) => skill,
): Promise<string[]> {
  if (!existing) {
    return requestedAgents;
  }
  const reconciliation = await reconcileLock(
    {
      gatewayVersion: "",
      plugins: { plugin: existing },
      scope: "project",
      version: LOCKFILE_VERSION,
    },
    lockEnvironment,
  );
  const healthy = new Set(
    reconciliation.present.filter((item) => item.pluginId === "plugin").map((item) => item.agent),
  );
  return requestedAgents.filter((agent) => {
    const locked = existing.agents[agent];
    if (
      locked &&
      (projectorOverride === PROJECTOR_NATIVE || projectorOverride === PROJECTOR_EXPLODE) &&
      agentProjector(existing, agent) !== projectorOverride
    ) {
      return true;
    }
    if (!healthy.has(agent)) {
      return true;
    }
    // A renamed destination (receipt alias) covers its capability.
    return !agentCoversSkills(
      locked,
      requestedSkills.map((skill) => destinationOf(agent, skill)),
    );
  });
}

/**
 * Whether an agent install already tracks every requested skill directory.
 */
function agentCoversSkills(
  install: import("./lockfile.ts").AgentInstall | undefined,
  requestedSkills: string[],
): boolean {
  if (!install) {
    return false;
  }
  if (isCliOwnedNativeInstall(install, install.projector)) {
    const tracked = skillNamesFromFiles(install.files);
    if (tracked.size === 0) {
      return true;
    }
    return requestedSkills.every((name) => tracked.has(name));
  }
  const tracked = skillNamesFromFiles(install.files);
  return requestedSkills.every((name) => tracked.has(name));
}

/**
 * Whether rematerializing this agent is a repair of the locked projector.
 *
 * An explicit ``--projector`` that differs from the lock is a cutover install,
 * not a repair.
 */
function isRepairInstall(
  existing: import("./lockfile.ts").PluginLockEntry,
  agent: string,
  options: { projector?: "native" | "explode" | null; skills: string[] },
): boolean {
  const locked = existing.agents[agent];
  if (!locked || !agentCoversSkills(locked, options.skills)) {
    return false;
  }
  const override = options.projector;
  if (
    (override === PROJECTOR_NATIVE || override === PROJECTOR_EXPLODE) &&
    agentProjector(existing, agent) !== override
  ) {
    return false;
  }
  return true;
}

/**
 * Split agents into explode, tree-drop native and CLI-native lanes by the
 * host's registered native route.
 */
function partitionProjectorLanes(
  agents: string[],
  override: "native" | "explode" | null | undefined,
  vendor: boolean,
  existing?: import("./lockfile.ts").PluginLockEntry,
  doctorCapabilities: Record<string, "native" | "explode"> = {},
): { cliNative: string[]; treeNative: string[]; explode: string[] } {
  const explode = [];
  const treeNative = [];
  const cliNative = [];
  for (const agent of agents) {
    const projector = projectorForAgent(agent, override, vendor, existing, doctorCapabilities);
    if (projector === PROJECTOR_EXPLODE) {
      explode.push(agent);
    } else if (nativeRoute(agent)?.kind === "tree") {
      treeNative.push(agent);
    } else {
      cliNative.push(agent);
    }
  }
  return { cliNative, treeNative, explode };
}

/**
 * Delete a previous projection after a successful projector override.
 *
 * ``sk doctor --migrate`` is the user-facing cutover; ``--projector`` on a
 * locked agent takes the same install path and must not leave the old dests
 * host-visible.
 */
async function removeSupersededProjections(args: {
  agents: string[];
  doctorCapabilities: Record<string, "native" | "explode">;
  existing: import("./lockfile.ts").PluginLockEntry | undefined;
  extras: NonNullable<Parameters<typeof install>[4]>;
  lockEnvironment: LockEnvironment;
  pluginId: string;
  projectRoot?: PinnedRoot;
  projectorOverride: "native" | "explode" | null | undefined;
  scope: "global" | "project";
  vendor: boolean;
}): Promise<void> {
  if (!args.existing) {
    return;
  }
  const warn = args.extras.warn ?? ((message) => console.warn(message));
  for (const agent of args.agents) {
    const previous = args.existing.agents[agent];
    if (!previous) {
      continue;
    }
    const next = projectorForAgent(
      agent,
      args.projectorOverride,
      args.vendor,
      args.existing,
      args.doctorCapabilities,
    );
    if (agentProjector(args.existing, agent) === next) {
      continue;
    }
    try {
      await removeLockedAgentProjection(
        args.pluginId,
        { ...args.existing, agents: { [agent]: previous } },
        agent,
        {
          exec: args.extras.exec,
          force: true,
          hash: args.lockEnvironment!.hash,
          lockEnvironment: args.lockEnvironment,
          ...(args.projectRoot ? { projectRoot: args.projectRoot } : {}),
          remove: args.extras.remove,
          scope: args.scope,
          warn,
        },
      );
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      warn(
        `installed ${args.pluginId} on ${agent} but could not remove the old projection: ${detail}`,
      );
      throw error;
    }
  }
}

/**
 * Projector for one agent: explicit ``--projector`` wins, else the locked
 * per-agent value, else the doctor cache, else the host default.
 */
function projectorForAgent(
  agent: string,
  override: "native" | "explode" | null | undefined,
  vendor: boolean,
  existing?: import("./lockfile.ts").PluginLockEntry,
  doctorCapabilities: Record<string, "native" | "explode"> = {},
): "native" | "explode" {
  if (vendor || override === PROJECTOR_NATIVE || override === PROJECTOR_EXPLODE) {
    const projector = resolveProjector(agent, override, { vendor });
    assertProjectorSupported(agent, projector);
    return projector;
  }
  if (existing?.agents?.[agent]) {
    const projector = agentProjector(existing, agent);
    assertProjectorSupported(agent, projector);
    return projector;
  }
  if (
    doctorCapabilities[agent] === PROJECTOR_NATIVE ||
    doctorCapabilities[agent] === PROJECTOR_EXPLODE
  ) {
    assertProjectorSupported(agent, doctorCapabilities[agent]);
    return doctorCapabilities[agent];
  }
  const projector = resolveProjector(agent, override, { vendor });
  assertProjectorSupported(agent, projector);
  return projector;
}

/**
 * plugin.json description for a first-party bundle or baked vendor plugin.
 */
async function pluginDescription(
  pluginId: string,
  vendor: { id: string } | undefined,
  bakedPlugin: import("./catalog.ts").BakedPlugin | null = null,
): Promise<string> {
  if (bakedPlugin?.description) {
    return bakedPlugin.description;
  }
  if (vendor) {
    return `${pluginId} [baked from vendor '${vendor.id}']`;
  }
  const bundles = await loadBundles();
  return bundles.groups[pluginId]?.description ?? pluginId;
}

/**
 * Compose the adapter plans an unattended install would apply, without
 * writing, executing a host CLI or probing hosts (doctor's cache is read).
 * With `--unmanaged` it prints the skills CLI command the handoff would run
 * and runs nothing.
 *
 * @returns Deterministic plan text (see `formatPlans`).
 * @throws {Error} When no agent is named; dry runs never detect agents.
 */
export async function dryRunInstall(
  options: Parameters<typeof install>[0],
  lockEnvironment: NonNullable<Parameters<typeof install>[3]> = {},
  extras: Omit<NonNullable<Parameters<typeof install>[4]>, "dryRun"> = {},
): Promise<string> {
  if (options.agents.length === 0 && !options.unmanaged) {
    throw new Error("install --dry-run needs at least one -a/--agent");
  }
  const plans: AdapterPlan[] = [];
  const handoffs: string[] = [];
  for (const batch of await batchesFromCliOptions(options)) {
    await install(
      { ...options, bundle: batch.pluginId, skills: batch.skills, vendor: batch.vendor },
      undefined,
      undefined,
      lockEnvironment,
      {
        ...extras,
        dryRun: (composed, handoff) => {
          plans.push(...composed);
          if (handoff) {
            handoffs.push(`handoff\tunmanaged\tbunx ${handoff.join(" ")}\tnot executed (dry run)`);
          }
        },
      },
    );
  }
  if (handoffs.length > 0) {
    return [UNMANAGED_HANDOFF_LABEL, ...handoffs].join("\n");
  }
  if (plans.length === 0) {
    return "nothing to install: every requested agent is already present";
  }
  return formatPlans(plans, {
    cwd: lockEnvironment.cwd ?? process.cwd(),
    home: lockEnvironment.home ?? homedir(),
  });
}

/**
 * Create an interactive installer session.
 *
 * Runs one upstream install per selected catalog so mixed first-party + vendor
 * picks complete in a single interactive session.
 */
export async function installInteractively(
  options: {
    agents: string[];
    bundle: string | null;
    copy: boolean;
    global: boolean;
    onConflict: string | null;
    project: boolean;
    skills: string[];
    unmanaged?: boolean;
    vendor: string | null;
    yes: boolean;
  },
  ui: ReturnType<typeof createClackUi> = createClackUi(),
  dependencies: WizardDependencies & { install?: typeof install } = {},
): Promise<void> {
  const completed = await completeInteractively(options, ui, dependencies);
  const installFn = dependencies.install ?? install;
  if (!dependencies.install) {
    // Every batch is judged before the first one runs (#584).
    await preflightInstall(
      completed.installBatches.map((batch) => ({
        ...completed,
        bundle: batch.pluginId,
        skills: batch.skills,
        vendor: batch.vendor,
      })),
    );
  }
  const finished = [];
  const totals = { alreadyPresent: 0, installed: 0, repaired: 0 };
  for (const batch of completed.installBatches) {
    try {
      const counts = await installFn({
        ...completed,
        bundle: batch.pluginId,
        vendor: batch.vendor,
        skills: batch.skills,
      });
      totals.alreadyPresent += counts.alreadyPresent;
      totals.installed += counts.installed;
      totals.repaired += counts.repaired;
      finished.push(batch.pluginId);
    } catch (error) {
      const detail = error instanceof Error ? error.message : String(error);
      throw new Error(
        `Install failed for "${batch.pluginId}" after completing: ` +
          `${finished.length > 0 ? finished.join(", ") : "none"}. ${detail}`,
      );
    }
  }
  console.log(formatInstallCounts(totals));
}

/** plus optional ``vendor:<id>`` shortcuts that expand to every baked slice. */
export interface InstallCart {
  firstParty: string[];
  vendors: string[];
}

/** One upstream `skills add` invocation for a single plugin. */
export interface InstallBatch {
  pluginId: string;
  vendor: string | null;
  skills: string[];
}

/** Installed-state and update signals surfaced by the install wizard. */
export interface WizardSignals {
  lock: { plugins: Record<string, import("./lockfile.ts").PluginLockEntry> };
  gatewayUpdate: { current: string; latest: string } | null;
  driftedVendors: Set<string>;
  driftedSkills: Set<string>;
}

/** Injectable fetch/env/lockfile dependencies for the wizard's soft signals. */
export type WizardDependencies = import("./update-check.ts").UpdateCheckDependencies & {
  sourceRoot?: string | null;
  lockEnvironment?: LockEnvironment;
};
