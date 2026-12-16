// Child process for the resumed-marketplace-add tests: install global Copilot
// `review` and SIGKILL itself inside the marketplace add, after the host
// command ran: before its done record (`during`), or before the journal saw
// the host's answer at all (`exec`).
import { install } from "../../lib/install.ts";

const {
  cwd,
  home,
  killIn = "during",
  sources,
} = JSON.parse(process.argv[2]!) as {
  cwd: string;
  home: string;
  killIn?: "during" | "exec";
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
      if (added && killIn === "exec") {
        // The host has the marketplace; the journal never learns it.
        process.kill(process.pid, "SIGKILL");
      }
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
