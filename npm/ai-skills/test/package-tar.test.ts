import { expect, test } from "bun:test";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { runTar, tarInvocation } from "../scripts/package-tar.ts";

test.each(["D:\\build dir", "D:/build dir"])("keeps %s out of tar arguments", (root) => {
  const separator = root[2];
  const archive = `${root}${separator}launcher.tgz`;
  const list = tarInvocation(archive, "list");
  const manifest = tarInvocation(archive, "manifest");
  const extract = tarInvocation(archive, { extractTo: root });
  for (const { cmd, stdin } of [list, manifest, extract]) {
    expect(cmd.join(" ")).not.toMatch(/[a-z]:[\\/]/i);
    expect(cmd).not.toContain("-C");
    expect(stdin.name).toBe(archive);
  }
  expect(list.cmd).toEqual(["tar", "-tzf", "-"]);
  expect(manifest.cmd).toEqual(["tar", "-xOzf", "-", "package/package.json"]);
  expect(extract.cmd).toEqual(["tar", "-xzf", "-"]);
  expect(extract.cwd).toBe(root);
});

test("lists, reads and extracts a gzipped package through stdin", async () => {
  const root = await mkdtemp(join(tmpdir(), "package-tar-"));
  try {
    const archive = join(root, "launcher.tgz");
    const member = "package/package.json";
    const manifest = '{"name":"example"}';
    const tar = new Bun.Archive({ [member]: manifest });
    await Bun.write(archive, Bun.gzipSync(await tar.bytes()));
    expect(await Bun.file(archive).slice(0, 2).bytes()).toEqual(new Uint8Array([0x1f, 0x8b]));
    expect(runTar(archive, "list").trim().split("\n")).toContain(member);
    expect(runTar(archive, "manifest")).toBe(manifest);
    runTar(archive, { extractTo: root });
    expect(await Bun.file(join(root, member)).text()).toBe(manifest);
  } finally {
    await rm(root, { force: true, recursive: true });
  }
});
