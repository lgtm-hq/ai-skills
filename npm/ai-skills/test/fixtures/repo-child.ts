// Child process for crash-injection tests: install the repo-world plugin and
// SIGKILL itself at the op that edits the repository's exclude file, either
// inside it (before its done record) or right after it is durably done.
import { join } from "node:path";

import { planOps } from "../../lib/adapters/execute.ts";
import { installInto } from "./repo-world.ts";
import type { RepoWorld } from "./repo-world.ts";

const [worldJson, phase = "during"] = process.argv.slice(2);
const world = JSON.parse(worldJson!) as RepoWorld;
const exclude = join(world.repo, ".git", "info", "exclude");
let target = -1;
await installInto(world, {
  inspect: (plans) => {
    target = planOps(plans).findIndex(
      ({ op }) => op.kind === "write-file" && op.shared === true && op.path === exclude,
    );
  },
});
if (target < 0) {
  throw new Error("the plan has no exclude edit");
}
const crash = (index: number) => {
  if (index === target) {
    process.kill(process.pid, "SIGKILL");
  }
};
await installInto(world, {
  journal: phase === "during" ? { duringOp: crash } : { afterOp: crash },
});
