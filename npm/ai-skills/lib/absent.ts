import { lstat, stat } from "node:fs/promises";
import { dirname } from "node:path";

/**
 * Whether `path` is really absent: nothing exists at it, and no part of the
 * way to it is a dangling symlink. A read that fails with ENOENT through a
 * broken link is not proof of absence, so ownership checks that call this
 * fail closed (#584).
 */
export async function isTrulyAbsent(path: string): Promise<boolean> {
  for (let current = path; ; current = dirname(current)) {
    const info = await lstat(current).catch((error: unknown) => {
      if (isMissing(error)) {
        return null;
      }
      throw error;
    });
    if (info) {
      if (info.isSymbolicLink()) {
        // A link at or above the path: absent only if it resolves and the
        // path below it is genuinely missing.
        const target = await stat(current).catch(() => null);
        return current !== path && target !== null && target.isDirectory();
      }
      // The nearest existing ancestor (or the path itself) is real.
      return current !== path && info.isDirectory();
    }
    if (dirname(current) === current) {
      return true;
    }
  }
}

function isMissing(error: unknown): boolean {
  return Boolean(error && typeof error === "object" && "code" in error && error.code === "ENOENT");
}
