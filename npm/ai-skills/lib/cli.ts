import { readFile } from "node:fs/promises";
import { join } from "node:path";
import { parseArgs } from "node:util";
import { stringify } from "yaml";
import { adoptSkills } from "./adopt.ts";
import { loadVendors } from "./catalog.ts";
import { formatHelp, gatewayVersion } from "./help.ts";
import { runDoctor } from "./doctor.ts";
import { listSkills, removeSkills, updateSkills } from "./gateway-commands.ts";
import {
  batchesFromCliOptions,
  delegateArtifactCommand,
  dryRunInstall,
  install,
  installInteractively,
} from "./install.ts";
import {
  parseArguments,
  resolveScope,
  validateUnattendedCommandOptions,
  validateUnattendedOptions,
} from "./options.ts";
import { rollbackGeneration } from "./journal/rollback.ts";
import { loadPolicy } from "./policy/load.ts";
import {
  planExecutables,
  requireTransport,
  requireUnsignedCatalogAllowed,
} from "./policy/evaluate.ts";
import { formatInstallCounts } from "./ui.ts";

/**
 * Render vendor pins from baked package data.
 */
async function printVendors(): Promise<void> {
  const { vendors } = await loadVendors();
  for (const vendor of vendors) {
    console.log(`${vendor.id}\t${vendor.repo}\t${vendor.sha}\t${vendor.license}`);
  }
}

/**
 * Render lock-managed plugin records, annotating missing or modified installs.
 */
async function printLockedSkills(options: { global: boolean; project: boolean }): Promise<void> {
  const plugins = await listSkills(options);
  for (const plugin of plugins) {
    const status = plugin.status ? `\t${plugin.status}` : "";
    const agents = plugin.agentNames
      .map((agent) => {
        const agentStatus = plugin.agentStatus?.[agent];
        return agentStatus ? `${agent}:${agentStatus}` : agent;
      })
      .join(",");
    const skills = (plugin.skills ?? []).join(",");
    console.log(
      `${plugin.name}\t${plugin.vendor}\t${plugin.repo}\t${plugin.sha}\t${agents}\t${skills}${status}`,
    );
  }
}

/**
 * Whether `install --dry-run` asks for the composed adapter plan.
 *
 * With any other artifact option, or an artifact directory in the
 * environment, the dry run belongs to the bundled engine (filter result).
 */
export function isAdapterDryRun(
  command: string,
  engine: string[],
  environment: Record<string, string | undefined> = process.env,
): boolean {
  return (
    command === "install" &&
    engine.length === 1 &&
    engine[0] === "--dry-run" &&
    !environment.AI_SKILLS_ARTIFACTS
  );
}

/**
 * Run the wrapper command.
 */
export async function runCli(argv: string[]): Promise<void> {
  if (argv[0] === "trust") return delegateArtifactCommand(argv);
  if (argv[0] === "plan") {
    const { values } = parseArgs({
      args: argv.slice(1),
      options: {
        artifacts: { type: "string", default: process.env.AI_SKILLS_ARTIFACTS },
        profile: { type: "string" },
        "repo-root": { type: "string" },
        json: { type: "boolean" },
      },
    });
    if (!values.artifacts) throw new Error("specify --artifacts DIR or AI_SKILLS_ARTIFACTS");
    const policy = await loadPolicy({ cwd: values["repo-root"], profilePath: values.profile });
    requireTransport(policy, "file");
    const data = await readFile(join(values.artifacts, "index.json"));
    const decisions = planExecutables(
      policy,
      JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(data)),
    );
    if (values.json) console.log(JSON.stringify(decisions));
    else
      for (const decision of decisions) {
        if (decision.state === "granted") console.log(decision.id, decision.state);
        else {
          console.log(decision.id, decision.state, decision.reason);
          if (decision.grant) {
            console.log("surface delta", JSON.stringify(decision.delta));
            console.log(stringify({ policy: { trust: { grants: [decision.grant] } } }));
          }
        }
      }
    return;
  }
  const { command, display, notices, options } = parseArguments(argv);
  if (display) {
    console.log(
      display === "version"
        ? gatewayVersion()
        : formatHelp(argv[0] === command ? command : undefined),
    );
    return;
  }
  for (const notice of notices) {
    console.warn(`note: ${notice}`);
  }
  const adapterDryRun = isAdapterDryRun(command, options.engine);
  if (command === "install" && (adapterDryRun || !options.engine.length)) {
    // The wizard and batch selector open the baked catalog before install().
    const policy = await loadPolicy();
    requireUnsignedCatalogAllowed(policy);
    requireTransport(policy, options.unmanaged ? "git" : "file");
  }
  if (adapterDryRun) {
    console.log(await dryRunInstall(options));
    return;
  }
  if (options.engine.length > 0) {
    // Artifact consumption is engine-owned; forward the command explicitly.
    await delegateArtifactCommand(argv[0] === command ? argv : [command, ...argv]);
    return;
  }
  if (command === "vendors") {
    await printVendors();
    return;
  }
  if (command === "list") {
    validateUnattendedCommandOptions(options, { requireAgents: false });
    await printLockedSkills(options);
    return;
  }
  const keep = { keepGenerations: options.keepGenerations };
  if (command === "remove") {
    validateUnattendedCommandOptions(options);
    await removeSkills({ ...options, ...keep });
    return;
  }
  if (command === "update") {
    validateUnattendedCommandOptions(options);
    await updateSkills({ ...options, ...keep });
    return;
  }
  if (command === "rollback") {
    validateUnattendedCommandOptions(options, { requireAgents: false });
    const result = await rollbackGeneration({
      dryRun: options.dryRun,
      scope: resolveScope(options),
      ...keep,
    });
    console.log(result.text);
    if (!options.dryRun) {
      console.log(`rolled back\tgeneration ${result.from} -> ${result.to}`);
    }
    return;
  }
  if (command === "adopt") {
    validateUnattendedCommandOptions(options, { requireAgents: false });
    await adoptSkills(options);
    return;
  }
  if (command === "doctor") {
    validateUnattendedCommandOptions(options, { requireAgents: false });
    const result = await runDoctor(options);
    if (result.repaired.length > 0) {
      console.log(`repaired\t${result.repaired.join(",")}`);
    }
    if (result.migrated.length > 0) {
      console.log(`migrated\t${result.migrated.join(",")}`);
    }
    return;
  }
  validateUnattendedOptions(options);
  if (options.yes) {
    const totals = { alreadyPresent: 0, installed: 0, repaired: 0 };
    const finished = [];
    for (const batch of await batchesFromCliOptions(options)) {
      try {
        const counts = await install({
          ...options,
          ...keep,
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
    return;
  }
  await installInteractively(options);
}
