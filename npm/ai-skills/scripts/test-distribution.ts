/** Compatibility clients only. Exercise a real signed release from an isolated mirror. */
import { strict as assert } from "node:assert";
import { createHash } from "node:crypto";
import { mkdir, mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { parse } from "yaml";
import { RUNTIME_TARGETS } from "../lib/runtime.ts";
import { runTar } from "./package-tar.ts";

const assets = resolve(process.argv[2]!);
const target = `${process.platform === "win32" ? "windows" : process.platform}-${process.arch}`;
const targets = process.argv.includes("--native") ? [target] : RUNTIME_TARGETS;
const files = ["catalog.tgz", "launcher.tgz", ...targets.map((id) => `ai-skills-${id}.tgz`)];
const packages = new Map<
  string,
  { file: string; version: string; metadata: Record<string, unknown> }
>();
for (const name of files) {
  const file = join(assets, name);
  const metadata = JSON.parse(runTar(file, "manifest"));
  assert(!metadata.scripts);
  packages.set(metadata.name, { file, version: metadata.version, metadata });
}
const wrapper = "@lgtm-hq/ai-skills";
const version = packages.get(wrapper)!.version;
const data = packages.get(wrapper + "-artifacts")!.metadata;
assert(!data.dependencies);
const expected = (data.aiSkills as { packages: Record<string, string> }).packages["lgtm-hq/git-pr"];
assert(expected);
const mirror = Bun.serve({
  hostname: "127.0.0.1",
  port: 0,
  async fetch(request) {
    const path = decodeURIComponent(new URL(request.url).pathname.slice(1));
    const [name, archive] = path.split("/-/");
    const item = packages.get(name!);
    if (!item) return new Response(null, { status: 404 });
    if (archive) return new Response(Bun.file(item.file));
    const dist = {
      tarball: new URL(`/${name}/-/${name!.split("/")[1]}-${version}.tgz`, request.url).href,
      integrity:
        "sha512-" +
        createHash("sha512")
          .update(await readFile(item.file))
          .digest("base64"),
    };
    return Response.json({
      name,
      "dist-tags": { latest: version },
      versions: { [version]: { ...item.metadata, dist } },
    });
  },
});
const registry = mirror.url.href;

type Transport = "file" | "npm" | "git" | "release-asset";
async function scenario(
  client: "bun" | "npm" | "offline" | "direct",
  source?: { transport: Transport; ref: string },
): Promise<void> {
  const home = await mkdtemp(join(tmpdir(), "sk-consumer-"));
  const first = join(home, "first");
  const second = join(home, "second");
  await mkdir(first);
  await mkdir(second);
  const env = {
    PATH: process.env.PATH,
    SystemRoot: process.env.SystemRoot,
    HOME: home,
    USERPROFILE: home,
    APPDATA: join(home, "AppData/Roaming"),
    LOCALAPPDATA: join(home, "AppData/Local"),
    BUN_INSTALL: join(home, "bun"),
    BUN_INSTALL_CACHE_DIR: join(home, "cache"),
    NPM_CONFIG_CACHE: join(home, "npm-cache"),
    NPM_CONFIG_PREFIX: join(home, "prefix"),
    NPM_CONFIG_USERCONFIG: join(home, ".npmrc"),
    NPM_CONFIG_REGISTRY: registry,
  };
  async function run(cmd: string[], cwd: string, isolated = false): Promise<string> {
    const child = Bun.spawn(cmd, {
      cwd,
      env: isolated ? { ...env, PATH: "" } : env,
      stdout: "pipe",
      stderr: "pipe",
    });
    const [status, stdout, stderr] = await Promise.all([
      child.exited,
      new Response(child.stdout).text(),
      new Response(child.stderr).text(),
    ]);
    assert.equal(status, 0, `${client}: ${cmd.join(" ")}\n${stdout}\n${stderr}`);
    return stdout;
  }
  try {
    let command: string[];
    const install = ["install", "--global"];
    if (client === "bun") {
      await mkdir(join(home, ".cursor"));
    } else {
      install.push("-a", "cursor", "--bundle", "git-pr", "-y");
    }
    if (client === "direct") {
      runTar(join(assets, `ai-skills-${target}.tgz`), { extractTo: home });
      const root = join(home, "package");
      command = [
        join(root, "python", process.platform === "win32" ? "python.exe" : "bin/python3"),
        "-I",
        "-B",
        join(root, "engine/__main__.py"),
      ];
      install.push("--from", source ? source.transport + ":" + source.ref : "file:" + assets);
    } else {
      const npm = Bun.which("npm");
      const node = Bun.which("node");
      assert(npm && node);
      const npmCommand =
        process.platform === "win32"
          ? [node, join(dirname(npm), "node_modules/npm/bin/npm-cli.js")]
          : [npm];
      const spec =
        client === "offline"
          ? [
              "--offline",
              ...["catalog.tgz", `ai-skills-${target}.tgz`, "launcher.tgz"].map((item) =>
                join(assets, item),
              ),
            ]
          : ["--registry", registry, wrapper + "@" + version];
      await run(
        [
          ...(client === "bun"
            ? [process.execPath, "add"]
            : [...npmCommand, "install", "--no-audit", "--no-fund"]),
          "--global",
          "--ignore-scripts",
          ...spec,
        ],
        first,
      );
      const bin =
        client === "bun"
          ? join(home, "bun/bin/sk")
          : join(home, "prefix", process.platform === "win32" ? "sk.cmd" : "bin/sk");
      command =
        process.platform === "win32" && client !== "bun"
          ? [node, join(home, "prefix/node_modules", wrapper, "dist/bin/skill.js")]
          : [bin];
    }
    const isolated = client === "direct" && (!source || source.transport === "file");
    await run([...command, ...install], first, isolated);
    const updated = await run([...command, "update", "--global"], second, isolated);
    assert(updated.includes(`installed=${version} target=${version}`));
    const profile = parse(await readFile(join(home, ".config/ai-skills/selection.yaml"), "utf8"));
    const receipt = profile.receipts["lgtm-hq/git-pr"];
    assert.equal(receipt.digest, expected);
    assert.equal(receipt.attestation, "verified");
    assert.equal(receipt.version, version);
    assert.equal(receipt.transport, source?.transport ?? (client === "direct" ? "file" : "npm"));
    const skill = join(home, ".cursor/skills/commit/SKILL.md");
    const installed = await readFile(skill);
    assert(installed.length);
    await run(
      [...command, "remove", "--global", "-a", "cursor", "--bundle", "git-pr", "-y"],
      second,
      isolated,
    );
    await assert.rejects(readFile(skill), { code: "ENOENT" });
    await run([...command, "rollback", "--global"], first, isolated);
    assert.deepEqual(await readFile(skill), installed);
    console.log(`${source?.transport ?? client} ${target} ${expected}`);
  } finally {
    await rm(home, { recursive: true, force: true });
  }
}
try {
  if (process.argv[3] === "--parity") {
    const marketplace = process.env.MARKETPLACE_REPOSITORY;
    const repository = process.env.GITHUB_REPOSITORY;
    assert(marketplace && repository);
    const refs = {
      file: assets,
      npm: wrapper + "-artifacts@" + version,
      git: `https://github.com/${marketplace}.git@v${version}`,
      "release-asset": `${repository}@v${version}`,
    };
    for (const transport of Object.keys(refs) as Transport[]) {
      await scenario("direct", { transport, ref: refs[transport] });
    }
  } else {
    for (const client of ["direct", "offline", "npm", "bun"] as const) await scenario(client);
    if (process.argv.includes("--https")) {
      const repository = process.env.GITHUB_REPOSITORY;
      assert(repository);
      await scenario("direct", { transport: "release-asset", ref: `${repository}@v${version}` });
    }
  }
} finally {
  mirror.stop(true);
}
