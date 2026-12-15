# ai-skills

<!-- markdownlint-disable MD033 MD013 -- badges and centered intro -->
<p align="center">
Canonical <a href="https://agentskills.io">Agent Skills</a> library — content ships as
<strong>plugins</strong> for Claude Code, Cursor, and GitHub Copilot.
</p>

<p align="center">
<a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License MIT"></a>
<a href="https://github.com/lgtm-hq/ai-skills/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://github.com/lgtm-hq/ai-skills/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI"></a>
<a href="https://github.com/lgtm-hq/ai-skills/releases/latest"><img src="https://img.shields.io/github/v/release/lgtm-hq/ai-skills?label=release" alt="Release"></a>
<a href="https://skills.sh/lgtm-hq/ai-skills"><img src="https://skills.sh/b/lgtm-hq/ai-skills" alt="skills.sh"></a>
</p>

<!-- markdownlint-enable MD033 MD013 -->

Validated **plugins** for real engineering workflows — commit, review, PR, and
language standards. Claude Code, Cursor, and GitHub Copilot are verified
hosts. Third-party vendor catalogs ship SHA-pinned via the gateway; curated
content stays first-party only.

## Install

The gateway (`sk`) installs whole **skill bundles**. Each bundle is a
plugin with a name and a list of skills. Run `sk` to choose from the
available bundles or use `--bundle <id>` to select one by ID.
`--skill <id>` is an alias for `--bundle <id>`. The `--vendor` flag
installs every baked bundle from that vendor.

Native projectors are the default for Cursor, Claude Code, and GitHub
Copilot when the doctor cache
(`~/.ai-skills/doctor.json`) says native — install probes and writes that
cache on a miss. Ambiguous Claude Code / Copilot probes ask once; `-y`
fails closed without writing the cache (`--mode user-explode` still
writes skill directories). Codex stays exploded. If you previously
used the skills CLI or a per-skill gateway cart, wipe and reinstall, or
switch to a host plugin marketplace command below.

Pin the gateway to a release. Native `marketplace add` tracks the default
branch unless you append a git tag. The npm version matches the git tag
(`@0.33.0` ↔ `v0.33.0`).

### Claude Code

```bash
claude plugin marketplace add lgtm-hq/ai-skills@v0.33.0
claude plugin install git-pr@ai-skills
```

### GitHub Copilot

```bash
copilot plugin marketplace add lgtm-hq/ai-skills
copilot plugin install git-pr@ai-skills
```

Copilot's add takes `OWNER/REPO` and tracks the default branch; install uses
the same kebab-case plugin ids as the table below.

### Cursor

**Local:** clone this repo and symlink the catalog into Cursor's local
plugin dir (`~/.cursor/plugins/local/ai-skills`). The generated Cursor
adapter is `.cursor-plugin/marketplace.json`; skill-list slicing still
lives in the Claude-format adapter
([ADR 0003](./docs/adr/0003-upstream-native-slicing.md)).

```bash
git clone https://github.com/lgtm-hq/ai-skills.git
mkdir -p ~/.cursor/plugins/local
ln -s "$(pwd)/ai-skills" ~/.cursor/plugins/local/ai-skills
```

**Native:** on Teams/Enterprise, import `lgtm-hq/ai-skills` from
**Dashboard → Plugins**, then install a plugin from Customize.

### Gateway (`sk`)

```bash
bun add -g @lgtm-hq/ai-skills@0.33.0
sk install -y --scope user -a cursor --bundle review
```

`skill` is an alias for `sk`. For a pinned, install-free run:

```bash
bunx --package=@lgtm-hq/ai-skills@0.33.0 sk install -y --scope user \
  -a cursor --bundle review
```

> [!NOTE]
> The published package does not ship the first-party catalog. Until #386
> ships installable artifacts, managed first-party installs such as the
> examples above need an ai-skills checkout (run `sk` from the repository);
> elsewhere they fail closed. Baked vendor plugins install anywhere. Add
> `--unmanaged` to hand the install to the upstream skills CLI instead, which
> writes no gateway lock.

Run `sk --help` for the command list, `sk install --help` for install
options and `sk --version` for the installed gateway version.
Unattended managed installs need an explicit scope and agent.
Use `--bundle <id>` with a first-party ID from the table below
(`git-pr`, `review`, `standards`) or a baked vendor ID (`document-skills`,
`hookify`). Use `--vendor <id>` for all bundles from a vendor.

For example, `sk install --bundle git-pr` includes the `commit` skill.
To install just that skill, run `npx skills add lgtm-hq/ai-skills --skill commit`.
This install is unmanaged and updated separately from `sk update`.

Every install has a delivery mode and a scope (`--mode`, `--scope`):

| Mode               | Scope                                         | Writes                                           |
| ------------------ | --------------------------------------------- | ------------------------------------------------ |
| `native-plugin`    | `user` (`project` where the host supports it) | host plugin store or CLI registration            |
| `user-explode`     | `user`                                        | host user directories, such as `~/.codex/skills` |
| `repo-materialize` | `project`                                     | the repository, such as `.cursor/skills`         |

A mode that does not fit the scope is rejected; the scope never changes
silently. `repo-materialize` creates only paths git does not track and hides
them in a managed block of `.git/info/exclude` (the file
`git rev-parse --git-path info/exclude` names, so worktrees and submodules
work). An install, update or remove that would change a tracked file is
`policy-blocked` before anything is written, and an install or update fails
and rolls back if an ignore rule (such as a `.gitignore` negation) would still
show its output to git. Output directories reached through a symlink (for
example a `.agents` or `.codex/skills` moved elsewhere and linked back) are
refused, and a replacement stops when a directory holds files the gateway did
not install. The repository's own `ai-skills.yaml` can set
`policy.repoMaterialize: committed` to keep the output visible to git instead;
it is then written as copies rather than links into one checkout (a reinstall
converts earlier links and drops their exclusions), and it may rewrite
tracked files the receipt owns. `overrides.collisions` in that file
(bare or qualified capability IDs) keeps, skips or renames a destination;
other collisions with content the gateway does not own are rejected before
anything is written, and a renamed destination is kept on later updates.
`--allow-marker-block` lets a shared file such as `AGENTS.md` receive a
managed, hash-checked block keyed by package ID; every other byte of the file
is kept, and updates of a recorded block need no new consent. `remove` takes
the block and the exclude entries out again (keeping any another worktree
still needs) and releases the project's skill store with its last consumer.
An explicit `--mode` is remembered per host under `modes:` in the consumer
profile (`~/.config/ai-skills/selection.yaml`).

Instructions, specialists and workflows are delivered only where host
evidence (`docs/parity`) marks the cell supported; any other cell fails
planning with its parity state before anything is written:

| Role        | Cursor (IDE)                              | Codex                             | Claude Code |
| ----------- | ----------------------------------------- | --------------------------------- | ----------- |
| instruction | `rules/<id>.mdc` (`alwaysApply`, `globs`) | `AGENTS.md` marker block (opt-in) | unverified  |
| specialist  | `agents/<id>.md`                          | unverified                        | unverified  |
| workflow    | `commands/<id>.md` (run only by `/<id>`)  | unverified                        | unverified  |

Cursor paths sit under `~/.cursor`, the repository's `.cursor`, or the user
plugin tree (which carries `.cursor-plugin/plugin.json`, the measured
envelope); Cursor's project plugin tree is `adapter-missing`. Codex reads
`~/.codex/AGENTS.md` (user) and the repository's `AGENTS.md` (project); a
`CODEX_HOME` pointing anywhere else is refused rather than written to a file
Codex would not read. Every directory from the home or project down to a
role entry must be a real directory, on install, remove and rollback.
Projection is strict: if a host would widen what the author allowed (a
user-only workflow or `disable-model-invocation` skill becoming
model-invocable, a glob-scoped instruction landing in an always-on file, a
dropped tool restriction), the install is rejected. An
`overrides.projection` entry in the repository's `ai-skills.yaml` (a regular
file, not a symlink) accepts that one loss for that one capability: it names
exactly the fully qualified capability ID
(`<publisher>/<package>:<role>/<id>`) and one field (`invocation`,
`activation` or `permissions`; a `scope` entry is valid but never authorizes
wider delivery), and an entry for one field never covers another. A
project request that a route delivers user-wide (the Claude Code and
Copilot CLIs) is refused for any capability that loses a field, since a
repository's answers cannot consent for every other project. The receipt
records every accepted loss and every narrowing one (such as a
model-invocable workflow delivered as a user-only Cursor command), also for
identical content found in place, and the plan reports them as lost fields.
Claude Code enforces `disable-model-invocation`; Codex and Cursor are not
recorded as enforcing it, so the six user-only skills are rejected there
unless accepted. A role entry is replaced or retired only when this
package's receipt owns it and it still holds the installed bytes: edited
entries and files the gateway never installed are kept. When the install
is given the package's role inventory, entries it no longer keeps retire
(and a marker block's generated `AGENTS.md` goes once empty, whichever
package's block leaves last); without one, installed entries and their
records stay as they are. Cursor plugin manifests are rewritten only while
they hold the bytes the gateway installed. An organization policy's allowed
roles apply to each role a delivery requests, `skill` only when the package
has skills.
The older `--projector native|explode` and `--global/--project` flags still
work and print a deprecation notice: `native` is `native-plugin`, and
`explode` is `user-explode` at user scope and `repo-materialize` at project
scope.

Without `--mode`, install consults
`sk doctor`'s host cache (`~/.ai-skills/doctor.json`) for hosts that are not
already locked or set in the profile: probe Claude Code / Copilot for a
working `plugin` subcommand, and Cursor for `~/.cursor/plugins/local/`.
Ambiguous Claude Code / Copilot probes ask once; `-y` fails closed without
writing the cache. Locked agents keep their mode until `--migrate` or
`--mode`. Codex stays exploded.
Vendor installs stay exploded. Native delivery installs only a locally
rendered, filtered copy of the plugin: Cursor gets a tree under
`plugins/local/`, and Claude Code / Copilot register a local marketplace
under `~/.ai-skills/native/<host>/` instead of the remote repository. Both
need a catalog checkout (`skills/` + `.claude-plugin/`). Without one, implicit
native falls back to file delivery, and `--mode native-plugin` fails closed.
Managed installs never hand off to the upstream `skills` CLI: a first-party
install with no local catalog fails closed. `--unmanaged` runs that CLI as an
explicit, labeled handoff that writes no gateway lock, so `sk` cannot verify,
update, remove or roll it back. `sk install --dry-run -a <host> …` prints the
composed destination plan (adapter, recovery guarantee, recorded deviations
and every file, link and host CLI operation) without writing anything.
With `--unmanaged`, `--dry-run` prints the skills CLI command the handoff
would run and runs nothing.
`sk doctor` prints capability, lock↔disk drift, and orphans;
`--repair` first recovers any interrupted transaction, then restores missing
files; `--migrate <host>` cutovers locked
first-party plugins on that host (native migrate skips vendor plugins).
`sk install --mode` cutovers one plugin.
See [docs/smoke-test.md](docs/smoke-test.md).

> [!WARNING]
> Pin the gateway to a release. Plugins are instructions your agents
> execute — bump deliberately.

## Plugins

First-party plugins, generated from `bundles.yaml`:

<!-- prettier-ignore-start -->
<!-- plugins:start -->
<!-- markdownlint-disable MD013 -->
<!-- Generated by scripts/generate_readme.py from bundles.yaml; do not edit by hand. -->

| Plugin | Id | Description | Skills |
| --- | --- | --- | --- |
| Git & PR Workflow | `git-pr` | Branching, commits, rebases, and pull requests. | [branch](skills/branch/SKILL.md), [commit](skills/commit/SKILL.md), [rebase](skills/rebase/SKILL.md), [pr](skills/pr/SKILL.md), [reconcile](skills/reconcile/SKILL.md), [issue](skills/issue/SKILL.md) |
| Review | `review` | Lint, test, and AI review before pushing or opening a PR. | [lint](skills/lint/SKILL.md), [test](skills/test/SKILL.md), [greptile](skills/greptile/SKILL.md), [coderabbit](skills/coderabbit/SKILL.md), [lintro-review](skills/lintro-review/SKILL.md) |
| Standards | `standards` | Language and CI coding standards applied while writing code. | [stand-general](skills/stand-general/SKILL.md), [stand-py](skills/stand-py/SKILL.md), [stand-ts](skills/stand-ts/SKILL.md), [stand-rust](skills/stand-rust/SKILL.md), [stand-odin](skills/stand-odin/SKILL.md), [stand-ci](skills/stand-ci/SKILL.md) |
| Raycast | `raycast` | Raycast extension development and store submissions. | [raycast](skills/raycast/SKILL.md), [pr-raycast](skills/pr-raycast/SKILL.md) |
| Analysis | `analysis` | Manual pre-review analysis of code, projects, and test suites. | [analyze-code](skills/analyze-code/SKILL.md), [analyze-project](skills/analyze-project/SKILL.md), [analyze-tests](skills/analyze-tests/SKILL.md), [audit-merges](skills/audit-merges/SKILL.md), [sweep-prs](skills/sweep-prs/SKILL.md) |
| Subagents | `subagents` | Autonomous agents that shepherd PRs and work issue backlogs. | [babysit-pr](skills/babysit-pr/SKILL.md), [backlog](skills/backlog/SKILL.md), [implement-issues](skills/implement-issues/SKILL.md), [which-pr](skills/which-pr/SKILL.md) |
| Testing | `testing` | Playwright and BATS test-writing standards. | [test-api](skills/test-api/SKILL.md), [test-ui](skills/test-ui/SKILL.md), [test-ui-qsf](skills/test-ui-qsf/SKILL.md), [test-shell](skills/test-shell/SKILL.md) |

Skills listed under `ungrouped` in `bundles.yaml` are not marketplace plugins. See [AGENTS.md](./AGENTS.md) for the full skill index.

<!-- markdownlint-enable MD013 -->
<!-- plugins:end -->
<!-- prettier-ignore-end -->

## Harness-agnostic by construction

The publishing manifest **`ai-skills.yaml`** (packages, exports and vendor
mappings) is the canonical input for host adapters. Host manifests under
`.claude-plugin/`, `.cursor-plugin/` and `.agents/plugins/` (Codex) are
generated adapters, built from the artifact index; do not edit them.
Contributors edit `ai-skills.yaml`, then run `uv run ai-skills-engine generate`.
CI fails if an adapter is stale or missing. The repo-root Codex adapter lists no
first-party plugin, because Codex would install the whole repository from a
`./` entry. Codex native delivery comes from built plugin trees (#384).

The catalog is harness-agnostic by construction: one authoring tree, per-host
JSON as build output. Settled _why_ lives in
[docs/adr/](./docs/adr/README.md).

## Vendors, pins, and locks

- **Vendors (v1):** `mattpocock/skills`, `anthropics/skills`,
  `anthropics/claude-plugins-official`, `JuliusBrussee/caveman`, and
  `davidondrej/skills`, full trees at a **commit SHA** (Renovate bumps SHAs).
  Discovery uses baked indexes shipped inside the npm package — no GitHub API at
  install time.
- `lock` and `repin` resolve standalone relative file aliases such as
  `AGENTS.md -> CLAUDE.md` inside a private checkout. They warn and skip
  optional links that escape the checkout, are malformed, dangle, form a
  cycle or point to a directory. Required files must still resolve.
  [ADR 0006](./docs/adr/0006-vendor-bake-safety.md) applies to ingested
  folders. A link inside or on the way to a skill or other payload tree
  fails the operation, even when its target is in the checkout.
- **Licenses:** see root [`NOTICE.md`](./NOTICE.md) and `vendors.yaml`.
- **Resolution lock:** the committed [`ai-skills.lock`](./ai-skills.lock)
  records vendor source digests and capability artifact digests so
  `ai-skills-engine build` rebuilds offline from a source cache (see
  [docs/artifacts.md](./docs/artifacts.md#resolution-lock-and-source-cache)).
  It is build-plane state, separate from the machine-local install state below.
- **Install receipts** (machine-local, never written into a repository):
  - Global: `~/.ai-skills/state/user/receipt.json`
  - Project: `~/.ai-skills/state/projects/<sha256 of the repo's real path>/receipt.json`
  - A receipt records the plugins, owned paths with their installed and
    previous hashes, host CLI registrations the gateway created, adapter
    fingerprints and the generation number. An unknown receipt version fails
    closed. `AI_SKILLS_STATE_DIR` relocates the state root.
  - Every `install`, `update`, `remove`, `adopt` and `rollback` runs as one journaled
    transaction under `~/.ai-skills/state/journal/<txn>/` while holding
    `~/.ai-skills/state/lock`; a second command waits, then fails naming the
    holder, and a lock left by a dead process is recovered. The next mutating
    command (or `sk doctor --repair`) finishes or undoes a transaction a crash
    interrupted. If it can do neither, it stops and prints the journal path.
  - Earlier gateway lockfiles (`~/.ai-skills/lock.json`,
    `./ai-skills-lock.json`, schema v2) are still read but never written;
    the first commit copies their entries into the receipt. From then on the
    receipt is authoritative and the old file is ignored and goes stale: edits
    to a committed `./ai-skills-lock.json` (a merge, a teammate's install) no
    longer reach this machine. Teams that shared that file should install (or
    `sk adopt`) on each machine; #586 converts and retires it. v1 locks are
    treated as empty. `list` annotates MISSING and MODIFIED installs instead
    of listing them as healthy.
- **`rollback`** restores the previous generation of a scope byte for byte,
  keeps and reports files edited locally since, and unregisters only host
  plugins the receipt records as created by that generation.
  `--dry-run` prints the compensating plan. One previous generation is kept
  by default; `--keep-generations <n>` on `install`, `update`, `remove` or
  `rollback` keeps more (or `0` for none).
- **`update`** refreshes lock-managed plugins whose pin moved or files
  drifted; current matching pins are a no-op. Entries missing on disk
  are pruned.
- **`remove`** deletes a whole plugin: hash-verified files only, with a
  warning for locally modified paths, then prunes empty directory trees.
- **`list`** shows installed plugins, per-agent status, and contained
  skill names (read-only).
- **`adopt`** imports existing `skills add` installs into the receipt
  from `skills-lock.json` + on-disk agent skill dirs (no reinstall).
  Ambiguous sources are skipped with a report under `-y`, or confirmed
  interactively.

```bash
sk vendors   # offline: baked vendors + SHAs
sk list --scope user
sk update -y --scope user -a cursor
sk adopt -y --scope project
sk rollback --scope project --dry-run
sk rollback --scope user
```

First-party gateway installs resolve `lgtm-hq/ai-skills@v0.33.0`.

## Verify a release

Every release ships a `skills-manifest.json` asset mapping each skill name to
the sha256 of its `SKILL.md`, attested with GitHub build provenance:

```bash
gh release download v0.33.0 -R lgtm-hq/ai-skills -p skills-manifest.json
gh attestation verify skills-manifest.json -R lgtm-hq/ai-skills
shasum -a 256 <install-dir>/<name>/SKILL.md  # compare against the manifest
```

Use the host's plugin or skills directory for `<install-dir>`.

## Community

- [Contributing](./CONTRIBUTING.md)
- [Support](./SUPPORT.md)
- [Security policy](./SECURITY.md)
- [Code of Conduct](./CODE_OF_CONDUCT.md)

## Repository layout

```text
skills/<name>/SKILL.md          # Canonical first-party skill definitions
bundles.yaml                    # Plugin groups + README table source of truth
vendors.yaml                    # SHA-pinned third-party vendor registry
vendor-indexes/                 # Baked skill indexes for the gateway picker
NOTICE.md                       # Third-party license notices for the npm package
npm/ai-skills/                  # @lgtm-hq/ai-skills gateway package
.claude-plugin/marketplace.json # Generated Claude marketplace adapter
.cursor-plugin/marketplace.json # Generated Cursor marketplace adapter
.agents/plugins/marketplace.json # Generated Codex marketplace adapter
docs/adr/                       # Plugin-canonical architecture decision records
AGENTS.md                       # Human- and agent-readable skill index
scripts/validate.sh             # Frontmatter, AGENTS, bundles, README, marketplace checks
tests/                          # Pytest wraps for scripts
.github/workflows/              # CI + org reusable workflows + npm publish
```

The plugin table above is generated from `bundles.yaml`. The release-tag /
npm-version pins in install examples are generated from `pyproject.toml`.
Edit the relevant source, then run
`uv run python scripts/generate_readme.py`. Architecture diagrams, CI
details, npm publish, and release mechanics live in
**[CONTRIBUTING.md](./CONTRIBUTING.md)**.

## License

MIT — see [LICENSE](./LICENSE).
