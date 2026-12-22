import { existsSync, readFileSync } from "node:fs";
import { installWith } from "./role-world.ts";

// Exit after the host rename and before the receipt commit, without unwinding.
const { world, call, file } = JSON.parse(process.argv[2]!);
await installWith(world, {
  ...call,
  journal: {
    afterOp() {
      if (existsSync(file) && readFileSync(file, "utf8").includes("example-cli")) {
        process.kill(process.pid, "SIGKILL");
      }
    },
  },
});
