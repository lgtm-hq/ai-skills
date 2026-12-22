import { existsSync, readFileSync } from "node:fs";
import { removeSkills } from "../../lib/gateway-commands.ts";
import { installWith } from "./role-world.ts";

// Exit after the host rename and before the receipt commit, without unwinding.
const { world, call, file, marker = "example-cli" } = JSON.parse(process.argv[2]!);
if (!call) {
  await removeSkills(
    { agents: [], global: true, project: false, skills: [], yes: true },
    {
      lockEnvironment: { home: world.home, cwd: world.repo },
      exec: async () => ({ status: 0, stdout: "ok", stderr: "" }),
      journal: {
        afterOp() {
          if (!existsSync(file)) process.kill(process.pid, "SIGKILL");
        },
      },
    },
  );
} else
  await installWith(world, {
    ...call,
    exec: async () => ({ status: 0, stdout: "ok", stderr: "" }),
    journal: {
      afterOp() {
        if (existsSync(file) && readFileSync(file, "utf8").includes(marker)) {
          process.kill(process.pid, "SIGKILL");
        }
      },
    },
  });
