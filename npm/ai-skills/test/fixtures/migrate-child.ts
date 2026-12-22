import { migrateV2 } from "../../lib/journal/migrate-v2.ts";

const [, , home, phase, index] = process.argv;
function crash(at: number) {
  if (at === Number(index)) process.kill(process.pid, "SIGKILL");
}
await migrateV2("global", { home }, { [phase!]: crash });
