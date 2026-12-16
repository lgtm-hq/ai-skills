/**
 * Trampoline for project-scoped host commands (#584).
 *
 * `spawnExec` starts this script with the pinned project root as its working
 * directory. A process's working directory is a directory, not a path: once
 * the trampoline has it, renaming or replacing the root path cannot change
 * it. The trampoline checks that its working directory is the pinned root
 * (`dev:ino` of `.`) and only then runs the host command, which inherits
 * that same directory. A root swapped between validation and spawn is
 * therefore refused instead of followed.
 *
 * Run as a script only: `<runtime> exec-in-root <command> [args...]`, with
 * the pinned identity in `AI_SKILLS_EXEC_ROOT_IDENTITY`.
 */
import { spawnSync } from "node:child_process";
import { statSync } from "node:fs";

/** Environment variable that carries the pinned `dev:ino`. */
const IDENTITY_ENV = "AI_SKILLS_EXEC_ROOT_IDENTITY";

/** Exit status when the working directory is not the pinned root. */
const REFUSED = 97;

const expected = process.env[IDENTITY_ENV];
const [command, ...args] = process.argv.slice(2);
const here = statSync(".");
if (!command || !expected || `${here.dev}:${here.ino}` !== expected) {
  process.stderr.write(
    "ai-skills: refusing to run a project host command: the working directory is not " +
      "the validated project root\n",
  );
  process.exitCode = REFUSED;
} else {
  const env = { ...process.env };
  delete env[IDENTITY_ENV];
  const result = spawnSync(command, args, { env, stdio: "inherit" });
  if (result.error) {
    process.stderr.write(`${result.error.message}\n`);
    process.exitCode = 127;
  } else {
    process.exitCode = result.status ?? 1;
  }
}
