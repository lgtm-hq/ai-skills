# The v0.33.0 TypeScript gateway

Use this guide if you installed `@lgtm-hq/ai-skills@0.33.0`.
That release ships the TypeScript gateway, baked vendor indexes and plugin
metadata. It has no optional platform runtime or signed catalog package.
The [Engine v2 launcher](artifacts.md#installing-a-pinned-distribution)
has a different command set.

## Migrate a gateway install

With the v2 launcher installed, preview the conversion with
`sk update --dry-run --global` or `sk install --dry-run --global`.
Run `sk update --global` to record existing
files and host registrations. Repeat with `--project` in each project.
The plan identifies tracked project files as committed and other output as
excluded. It does not grant permission to rewrite tracked files.
The plan marks linked host directories and external skill checkouts as
`kept linked`. Migration leaves those files under your control.

The gateway archives an untracked lock beside the original with the suffix
`.v2.migrated`. Tracked project locks stay in Git. Review the reported edits
and unowned files, including the old doctor cache. The gateway keeps them.
A second `sk update --global` can replace verified user skill files from the
signed catalog. Host registrations and project output remain separate.
Run `sk rollback` with the same scope to undo the latest generation.
When a removal changes both managed files and native installs, roll back
twice to restore the native installs first and the managed files second.

To convert an author repository, run
`uv run ai-skills-engine manifest migrate --from ./my-repo --publisher my-org`.
It creates `ai-skills.yaml` once, preserves the input files and records skill
renames under `overrides.collisions`.

## Install from a matching checkout

Start in an empty directory with Git, Bun and Node.js 20 or later.
Put Bun's global bin directory on `PATH`. If you already have the matching
checkout, skip the clone and run the remaining commands at its root.

```sh
git clone --depth 1 --branch v0.33.0 https://github.com/lgtm-hq/ai-skills.git .
bun add --global --ignore-scripts @lgtm-hq/ai-skills@0.33.0
sk install -y --global -a cursor --bundle review --projector explode
```

Expect `1 installed` on a fresh install. Without `skills/` and
`.claude-plugin/marketplace.json`, managed installs report "No local artifact".

Use `--global` for the user or `--project` for a repository. With `-y`, name
the scope, agent and plugin explicitly. In v0.33.0, use `--projector explode`
to place files and `--projector native` to request host registration.
The later `--scope` and `--mode` options are absent from this release.

```sh
sk install --global -a cursor --bundle git-pr --projector explode -y --dry-run
sk list --global
sk vendors
```

A dry run prints the plan. Omit `--dry-run` to install. The `git-pr` plugin
includes the `commit` skill. The gateway manages a whole plugin. Its explicit
`--unmanaged` handoff to the upstream skills CLI leaves no gateway receipt.
Manage those files separately.

## Choose a host

The gateway caches host probes in `~/.ai-skills/doctor.json`. Check the
[dry run and host behavior](smoke-test.md) before relying on native delivery.
The gateway renders local marketplaces for Claude Code and Copilot. Cursor
uses its local plugin directory. Codex and vendor installs use file delivery.

For a manual Cursor import on macOS or Linux, start in the pinned checkout.
Only use an unused destination and keep the checkout in place.

```sh
mkdir -p ~/.cursor/plugins/local
ln -s "$PWD" ~/.cursor/plugins/local/ai-skills
```

A manual link bypasses the gateway. Check your administrator's local import
policy first. Avoid installing the same skills by both routes.

## Manage gateway state

```sh
sk doctor -y --global -a cursor
sk update -y --global -a cursor
sk rollback --global --dry-run
```

- `list` reports the recorded plugins, agents and skill names. Investigate
  `MISSING` or `MODIFIED` before making changes.
- `update` refreshes managed pins and checks drift. `remove` targets whole
  plugins by ID with `--skill` in v0.33.0. It preserves modified files.
- `adopt` imports existing installations from `skills-lock.json` and the
  host directories. Review ambiguous matches interactively.
- `doctor --repair` recovers interrupted work and restores missing files.
  Use `doctor --migrate` to change the recorded delivery route.
- `rollback` restores the previous generation for a scope. Review the dry run
  first. The default retains one generation. Set `--keep-generations` on
  mutations to change retention.

The gateway records user ownership in `~/.ai-skills/state/user/receipt.json`.
Project receipts live under `~/.ai-skills/state/projects/<path-hash>/` and use
the repository's real path. `AI_SKILLS_STATE_DIR` relocates the state root.
A lock serializes changes. Each transaction has a recovery journal.

A receipt supersedes earlier schema-v2 records in `~/.ai-skills/lock.json`
or `./ai-skills-lock.json`. Editing the old file no longer changes ownership.
Keep the committed [resolution lock](artifacts.md#resolution-lock-and-source-cache)
separate. It describes build inputs and artifacts.

## Check pins before upgrading

`sk vendors` reads the baked indexes and reports vendor commit pins offline.
See [license notices](../NOTICE.md) and
[vendor ingestion](adr/0006-vendor-bake-safety.md).
To check a first-party skill against the v0.33.0 release, download its manifest
into an empty directory and compare the skill's SHA-256 with its entry.

```sh
gh release download v0.33.0 -R lgtm-hq/ai-skills -p skills-manifest.json
gh attestation verify skills-manifest.json -R lgtm-hq/ai-skills
shasum -a 256 ~/.cursor/skills/lint/SKILL.md
```

## Changes since v0.33.0

The packaged launcher and checkout on main share the Python engine for
[Claude Code and Cursor native skills](quickstart.md#claude-code-and-cursor-plugins).
Claude Code supports user and project registration. Cursor supports user
plugins only. Both routes enforce skill restrictions and strict parity checks.

The following table describes the later TypeScript gateway retained for legacy
installs. Do not rely on v0.33.0 to enforce the newer scope checks.

| TypeScript adapter | Native user scope                   | Native project scope               |
| ------------------ | ----------------------------------- | ---------------------------------- |
| Claude Code        | Yes                                 | Yes, explicit project registration |
| Cursor             | Yes, subject to policy              | Refused                            |
| Copilot            | User only, host behavior unverified | Refused                            |
| Codex              | No native gateway route             | Refused                            |

An unsupported explicit native request fails before writes. The file modes
are `user-explode` for user scope and `repo-materialize` for project scope.
The latter hides generated paths in Git's local exclude file and refuses tracked
files by default. A repository can opt into owned, committed copies with
`policy.repoMaterialize: committed`.

Shared files such as `AGENTS.md` require marker-block consent. The gateway
checks ownership and content hashes before replacing a block. It rejects
unapproved losses of invocation, activation or permission restrictions.
See [scope evidence](parity/README.md#findings-for-584) for the probe results.

After [migration](#migrate-a-gateway-install), use
`sk remove --project --bundle tools -y` in the project or
`sk remove --global --bundle tools -y` for user installs. Replace `tools` with
the package ID. You can also use `--skill` in place of `--bundle`.
The launcher removes [managed files](artifacts.md#installing-a-pinned-distribution)
through the engine and uses the original adapters for migrated native and
project installs. If a host command fails after file removal, retry the same command
to finish removing the plugin.
