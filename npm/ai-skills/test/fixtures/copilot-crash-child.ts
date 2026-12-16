// Child process for the resumed-marketplace-add test: install global Copilot
// `review` and SIGKILL itself inside the marketplace add, after the host
// command ran and before its done record.
import { install } from "../../lib/install.ts";

const { cwd, home, sources } = JSON.parse(process.argv[2]!) as {
  cwd: string;
  home: string;
  sources: Record<string, string>;
};
let added = false;
await install(
  {
    agents: ["copilot"],
    bundle: "review",
    copy: false,
    global: true,
    onConflict: "overwrite",
    project: false,
    projector: "native",
    skills: Object.keys(sources),
    vendor: null,
    yes: true,
  },
  undefined,
  undefined,
  { cwd, home },
  {
    exec: async (_command, args) => {
      added = args[1] === "marketplace" && args[2] === "add";
      return { status: 0, stderr: "", stdout: "ok" };
    },
    journal: {
      duringOp: () => {
        if (added) {
          process.kill(process.pid, "SIGKILL");
        }
      },
    },
    sourceSkills: sources,
    warn: () => {},
  },
);
