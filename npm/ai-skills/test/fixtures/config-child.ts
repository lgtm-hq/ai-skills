import { appendFileSync, existsSync, readFileSync } from "node:fs";
import { removeSkills } from "../../lib/gateway-commands.ts";
import { rollbackGeneration } from "../../lib/journal/rollback.ts";
import { installWith } from "./role-world.ts";

// Exit after the host rename and before the receipt commit, without unwinding.
const {
  world,
  call,
  file,
  marker = "example-cli",
  operation,
  log,
  original,
} = JSON.parse(process.argv[2]!);
const env = { home: world.home, cwd: world.repo };
const project = call?.scope === "project";
const exec = async (command: string, args: string[]) => {
  if (log) appendFileSync(log, JSON.stringify([command, ...args]) + "\n");
  return { status: 0, stdout: "ok", stderr: "" };
};
const journal = {
  afterOp() {
    const text = existsSync(file) ? readFileSync(file, "utf8") : null;
    if (original !== undefined ? text !== original : call ? text?.includes(marker) : text === null)
      process.kill(process.pid, "SIGKILL");
  },
};
if (operation === "rollback")
  await rollbackGeneration({ scope: project ? "project" : "global", env, exec, journal });
else if (!call || operation === "remove")
  await removeSkills(
    { agents: [], global: !project, project, skills: [], yes: true },
    { lockEnvironment: env, exec, journal },
  );
else await installWith(world, { ...call, exec, journal });
