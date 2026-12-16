import { execFileSync } from "node:child_process";

/** Bump when the shape of llms.txt, the task packets or catalog.json changes. */
export const SCHEMA_VERSION = 1;

export const CHANNELS = ["released", "main-unreleased"] as const;
export type Channel = (typeof CHANNELS)[number];

/** Stamp carried by every agent-facing artifact. */
export interface Provenance {
  schema_version: number;
  version: string;
  commit_sha: string;
  channel: Channel;
}

export type GitRunner = (args: string[]) => string | undefined;

const runGit: GitRunner = (args) => {
  try {
    return execFileSync("git", args, { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] })
      .toString()
      .trim();
  } catch {
    // Not a git checkout (for example a source tarball): the caller falls back.
    return undefined;
  }
};

/**
 * Resolve the provenance stamp for this build.
 *
 * `commit_sha` is the checked-out commit (SITE_COMMIT_SHA overrides it).
 * `channel` is `released` only when that commit (the stamped one, not
 * necessarily HEAD) carries the tag `v<version>`;
 * a shallow checkout without tags reports `main-unreleased`, the safe default.
 * SITE_CHANNEL overrides the channel.
 */
export function resolveProvenance(
  version: string,
  env: Record<string, string | undefined> = process.env,
  git: GitRunner = runGit,
): Provenance {
  const candidate = env.SITE_COMMIT_SHA || git(["rev-parse", "HEAD"]) || env.GITHUB_SHA || "";
  const commit = /^[0-9a-f]{40}$/.test(candidate) ? candidate : "";
  const override = env.SITE_CHANNEL as Channel | undefined;
  // Tags of the stamped commit, which SITE_COMMIT_SHA may set to other than HEAD.
  const tags = commit ? (git(["tag", "--points-at", commit]) ?? "").split("\n") : [];
  const channel: Channel =
    override && CHANNELS.includes(override)
      ? override
      : tags.includes(`v${version}`)
        ? "released"
        : "main-unreleased";
  return {
    schema_version: SCHEMA_VERSION,
    version,
    commit_sha: commit || "unknown",
    channel,
  };
}

/** Provenance header lines for the plain-text agent artifacts. */
export function provenanceLines(provenance: Provenance): string[] {
  return [
    `schema_version: ${provenance.schema_version}`,
    `version: ${provenance.version}`,
    `commit_sha: ${provenance.commit_sha}`,
    `channel: ${provenance.channel}`,
  ];
}
