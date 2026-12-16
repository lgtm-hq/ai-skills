import { strict as assert } from "node:assert";

type TarAction = "list" | "manifest" | { extractTo: string };

// GNU tar treats a Windows drive letter in -f as a remote host. Keep both
// filesystem paths out of argv and let Bun open the archive as stdin.
export function tarInvocation(archive: string, action: TarAction) {
  const stdin = Bun.file(archive);
  if (action === "list") return { cmd: ["tar", "-tzf", "-"], stdin };
  if (action === "manifest") {
    return { cmd: ["tar", "-xOzf", "-", "package/package.json"], stdin };
  }
  return { cmd: ["tar", "-xzf", "-"], stdin, cwd: action.extractTo };
}

export function runTar(archive: string, action: TarAction): string {
  const result = Bun.spawnSync(tarInvocation(archive, action));
  assert.equal(result.exitCode, 0, result.stderr.toString());
  return result.stdout.toString();
}
