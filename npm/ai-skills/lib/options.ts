import { COMMANDS } from "./help.ts";
import type { Command } from "./help.ts";
import { isKnownHost } from "./adapters/hosts.ts";
import { MODES, SCOPES } from "./adapters/types.ts";
import type { Mode, Scope } from "./adapters/types.ts";
import { PROJECTOR_EXPLODE, PROJECTOR_NATIVE } from "./lockfile.ts";
import { isMode, isScope, resolveDeliveryFlags } from "./modes/plan.ts";

/**
 * Minimum supported version of the upstream skills CLI (npm package `skills`).
 *
 * Pin a real published 1.x floor so `bunx skills@^…` resolves. Upstream is on
 * the 1.x line (there is no 0.16.0). Caret allows compatible 1.x patches.
 */
export const MINIMUM_SKILLS_VERSION = "1.5.0";

/**
 * Artifact-consumption options evaluated only by the bundled Python engine.
 *
 * The launcher checks arity and command placement, then forwards them
 * verbatim; verification, filtering, denies and the profile live in
 * `src/ai_skills_engine/install/` (ADR 0008).
 */
const ENGINE_VALUE_OPTIONS = new Set(["--exclude", "--deny-origin", "--digest", "--artifacts"]);
const ENGINE_FLAG_OPTIONS = new Set(["--frozen", "--dry-run", "--json"]);
const ENGINE_INSTALL_ONLY = new Set(["--exclude", "--deny-origin"]);

/**
 * Parse wrapper command-line arguments.
 *
 * @throws {Error} When an option is malformed or unsupported.
 */
export function parseArguments(argv: string[]): {
  command: Command;
  display?: "help" | "version";
  /** Deprecation notices for old flag spellings, printed by the CLI. */
  notices: string[];
  options: {
    engine: string[];
    agents: string[];
    /** `--allow-marker-block`: shared single files may get a managed block. */
    allowMarkerBlock: boolean;
    bundle: string | null;
    copy: boolean;
    /** `--mode`: delivery mode (set from a deprecated `--projector` too). */
    mode: Mode | null;
    /** `--scope`: install scope (set from deprecated `--global/--project` too). */
    scope: Scope | null;
    /** `rollback --dry-run`: print the compensating plan only. */
    dryRun: boolean;
    global: boolean;
    /** Generations whose preimages stay available to rollback; null keeps the default. */
    keepGenerations: number | null;
    migrate: string | null;
    project: boolean;
    projector: "native" | "explode" | null;
    repair: boolean;
    yes: boolean;
    onConflict: string | null;
    skills: string[];
    unmanaged: boolean;
    vendor: string | null;
  };
} {
  const explicit = Object.hasOwn(COMMANDS, argv[0] ?? "");
  const command = explicit ? (argv[0] as Command) : "install";
  const args = explicit ? argv.slice(1) : argv;
  const options: ReturnType<typeof parseArguments>["options"] = {
    agents: [],
    allowMarkerBlock: false,
    bundle: null,
    copy: false,
    mode: null,
    scope: null,
    dryRun: false,
    engine: [],
    global: false,
    keepGenerations: null,
    migrate: null,
    project: false,
    projector: null,
    repair: false,
    yes: false,
    onConflict: null,
    skills: [],
    unmanaged: false,
    vendor: null,
  };

  // Engine option names only; `options.engine` also holds their values.
  const engineNames: string[] = [];
  const bundleIds: string[] = [];
  for (let index = 0; index < args.length; index += 1) {
    const argument = args[index];
    const value = args[index + 1];
    if (argument === "--help" || argument === "-h") {
      return { command, display: "help", notices: [], options };
    }
    if (argument === "--version" || argument === "-V") {
      return { command, display: "version", notices: [], options };
    }
    if (argument === "--global" || argument === "-g") {
      options.global = true;
    } else if (argument === "--project") {
      options.project = true;
    } else if (argument === "--yes" || argument === "-y") {
      options.yes = true;
    } else if (argument === "--copy") {
      options.copy = true;
    } else if (argument === "--dry-run" && command === "rollback") {
      // The gateway's own dry run; for install/update it is an engine option.
      options.dryRun = true;
    } else if (argument === "--keep-generations") {
      if (value === undefined || !/^\d+$/.test(value)) {
        throw new Error("--keep-generations requires a non-negative integer");
      }
      options.keepGenerations = Number(value);
      index += 1;
    } else if (argument === "--unmanaged") {
      options.unmanaged = true;
    } else if (argument === "--agent" || argument === "-a") {
      if (!value) {
        throw new Error(`${argument} requires an agent name`);
      }
      options.agents.push(value);
      index += 1;
    } else if (argument === "--vendor") {
      if (!value) {
        throw new Error(`${argument} requires a value`);
      }
      options.vendor = value;
      index += 1;
    } else if (argument === "--bundle" || argument === "--skill") {
      if (!value || value.startsWith("-")) {
        throw new Error("--bundle <id> (alias --skill <id>) requires a bundle ID");
      }
      if (argument === "--bundle") {
        bundleIds.push(value);
      } else {
        options.skills.push(value);
      }
      index += 1;
    } else if (argument === "--projector") {
      if (value !== PROJECTOR_NATIVE && value !== PROJECTOR_EXPLODE) {
        throw new Error("--projector must be native or explode");
      }
      options.projector = value;
      index += 1;
    } else if (argument === "--mode") {
      if (!isMode(value)) {
        throw new Error(`--mode must be one of ${MODES.join(", ")}`);
      }
      options.mode = value;
      index += 1;
    } else if (argument === "--scope") {
      if (!isScope(value)) {
        throw new Error(`--scope must be one of ${SCOPES.join(", ")}`);
      }
      options.scope = value;
      index += 1;
    } else if (argument === "--allow-marker-block") {
      options.allowMarkerBlock = true;
    } else if (argument === "--on-conflict") {
      if (!["keep", "overwrite", "skip"].includes(value!)) {
        throw new Error("--on-conflict must be keep, overwrite, or skip");
      }
      options.onConflict = value!;
      index += 1;
    } else if (ENGINE_VALUE_OPTIONS.has(argument!)) {
      if (value === undefined || value === "") {
        throw new Error(`${argument} requires a value`);
      }
      options.engine.push(argument!, value);
      engineNames.push(argument!);
      index += 1;
    } else if (ENGINE_FLAG_OPTIONS.has(argument!)) {
      options.engine.push(argument!);
      engineNames.push(argument!);
    } else if (argument === "--repair") {
      options.repair = true;
    } else if (argument === "--migrate") {
      if (!value) {
        throw new Error("--migrate requires an agent name");
      }
      options.migrate = value;
      index += 1;
    } else {
      throw new Error(`Unknown option: ${argument}`);
    }
  }

  const unknownAgent = options.agents.find((agent) => !isKnownHost(agent));
  if (unknownAgent) {
    throw new Error(`Unknown agent: ${unknownAgent}`);
  }
  // `--projector` and `--global/--project` map onto `--mode/--scope` (with a
  // deprecation notice); an invalid mode/scope pair is rejected, never rerouted.
  const delivery = resolveDeliveryFlags({
    global: options.global,
    mode: options.mode,
    project: options.project,
    projector: options.projector,
    scope: options.scope,
  });
  Object.assign(options, delivery.flags);
  if (options.vendor && bundleIds.length > 0) {
    throw new Error("Choose only one source: --bundle or --vendor");
  }
  if (bundleIds.length > 0 && options.skills.length > 0) {
    throw new Error("Choose either --bundle or its alias --skill, not both");
  }
  // Maintenance and multi-bundle installs use the same list as the alias.
  if (bundleIds.length > 0) {
    if (
      command === "remove" ||
      command === "update" ||
      (command === "install" && bundleIds.length > 1)
    ) {
      options.skills = bundleIds;
    } else {
      options.bundle = bundleIds[0]!;
    }
  }
  // Judge placement on option names, never on values that look like options.
  const engineOption = engineNames[0];
  if (engineOption && command !== "install" && command !== "update") {
    throw new Error(`${engineOption} applies only to install and update`);
  }
  const installOnly = engineNames.find((name) => ENGINE_INSTALL_ONLY.has(name));
  if (installOnly && command !== "install") {
    throw new Error(`${installOnly} applies only to install; update replays the profile`);
  }
  if (options.unmanaged && command !== "install") {
    throw new Error("--unmanaged applies only to install");
  }
  // `--unmanaged --dry-run` only prints the handoff command (nothing runs);
  // other artifact options belong to the engine and cannot combine with it.
  if (options.unmanaged && options.engine.some((item) => item !== "--dry-run")) {
    throw new Error(
      "--unmanaged hands off to the skills CLI; it combines only with --dry-run, " +
        "which prints the handoff without running it",
    );
  }
  if (
    options.keepGenerations !== null &&
    !["install", "remove", "rollback", "update"].includes(command)
  ) {
    throw new Error("--keep-generations applies only to install, update, remove and rollback");
  }
  if (
    command === "rollback" &&
    (options.agents.length > 0 || options.skills.length > 0 || options.unmanaged)
  ) {
    throw new Error("rollback restores a whole scope. Omit --bundle, --skill and -a/--agent");
  }
  if (command === "vendors" && args.length > 0) {
    throw new Error("vendors does not accept options");
  }
  if (options.vendor && options.projector === PROJECTOR_NATIVE) {
    throw new Error("--mode native-plugin is first-party only; omit --vendor or use a file mode");
  }
  if (
    ["adopt", "doctor", "list", "remove", "rollback", "update"].includes(command) &&
    (options.bundle ||
      options.copy ||
      options.onConflict ||
      options.vendor ||
      options.projector ||
      options.mode ||
      options.allowMarkerBlock)
  ) {
    throw new Error(`${command} does not accept install source options`);
  }
  if (command === "adopt" && options.skills.length > 0) {
    throw new Error("adopt imports installed skills. Omit --bundle and --skill");
  }
  if (command !== "doctor" && (options.repair || options.migrate)) {
    throw new Error("--repair and --migrate are doctor-only");
  }
  if (command === "doctor" && options.skills.length > 0) {
    throw new Error("doctor does not accept --bundle or --skill");
  }
  if (options.migrate && !isKnownHost(options.migrate)) {
    throw new Error(`Unknown agent: ${options.migrate}`);
  }
  return { command, notices: delivery.notices, options };
}

/**
 * Validate options that are unsafe to infer non-interactively.
 *
 * @throws {Error} When unattended use leaves a product decision ambiguous.
 */
export function validateUnattendedOptions(options: {
  agents: string[];
  unmanaged?: boolean;
  global: boolean;
  project: boolean;
  yes: boolean;
  onConflict: string | null;
  skills: string[];
  vendor: string | null;
  bundle: string | null;
}): void {
  if (!options.yes) {
    return;
  }
  if (!options.global && !options.project) {
    throw new Error("-y requires an explicit --scope user or --scope project");
  }
  if (options.agents.length === 0 && !options.unmanaged) {
    throw new Error("-y requires at least one -a/--agent");
  }
  if (options.vendor && (options.bundle || options.skills.length > 0)) {
    throw new Error("Vendor installs include whole bundles. Omit --bundle and --skill");
  }
  if (!options.vendor && !options.bundle && options.skills.length === 0) {
    throw new Error("-y requires --bundle <id> (alias --skill <id>) or --vendor <id>");
  }
  if (options.bundle && options.skills.length > 0) {
    throw new Error("Choose either --bundle or its alias --skill, not both");
  }
  // Upstream `skills` has no conflict policy. Accept omitted/`overwrite` only so
  // keep|skip cannot silently no-op under a fail-closed API.
  if (options.onConflict && options.onConflict !== "overwrite") {
    throw new Error(
      `--on-conflict=${options.onConflict} is unsupported: upstream skills CLI has no conflict policy. Omit the flag, use overwrite, or remove the existing skill first.`,
    );
  }
}

/**
 * Resolve the installation scope, defaulting to global.
 */
export function resolveScope(options: { global: boolean; project: boolean }): "global" | "project" {
  return options.project ? "project" : "global";
}

/**
 * Validate unattended scope (and optionally agent) selections for maintenance commands.
 *
 * @throws {Error} When unattended maintenance would infer a scope or agent.
 */
export function validateUnattendedCommandOptions(
  options: { agents: string[]; global: boolean; project: boolean; yes: boolean },
  rules: { requireAgents?: boolean } = {},
): void {
  if (!options.yes) {
    return;
  }
  if (!options.global && !options.project) {
    throw new Error("-y requires an explicit --scope user or --scope project");
  }
  if (rules.requireAgents !== false && options.agents.length === 0) {
    throw new Error("-y requires at least one -a/--agent");
  }
}
