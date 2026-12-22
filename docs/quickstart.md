# Install and manage user skills

Engine v2 runs from the packaged `sk` launcher or a local build. Use one
source for the walkthrough. Both routes install the review package for Cursor
without the Greptile skill.

## Use the packaged launcher

Install the pinned launcher with the first command in the
[README quickstart](../README.md#install). It includes a matching catalog
and a platform-specific Python runtime. If the registry lacks that version,
[build from source](#build-from-source).

```sh
sk list
sk plan
sk install --scope user -a cursor --bundle review --exclude capability:lgtm-hq/review:skill/greptile -y --dry-run
```

Check the preview before installing the selected skills.

```sh
sk install --scope user -a cursor --bundle review --exclude capability:lgtm-hq/review:skill/greptile -y
sk doctor -a cursor
```

Expect an artifact receipt for `lgtm-hq/review` with `attestation=verified`.
Continue with [checking the selection](#check-the-selection).

## Build from source

You need Git, uv and network access to fill the source cache. Clone the
repository or start at the root of an existing checkout and skip the first
two commands. Review the checkout before installing its instructions.

```sh
git clone --depth 1 https://github.com/lgtm-hq/ai-skills.git
cd ai-skills
uv run ai-skills-engine lock --fetch
uv run ai-skills-engine build
uv run ai-skills-engine list --from file:dist/artifacts
uv run ai-skills-engine plan --artifacts dist/artifacts
```

Look for `lgtm-hq/review` in the list. The build checks the committed lock.
The plan reads catalog metadata and shows policy decisions. It cannot grant
permission or start a server.

Preview the selection before writing to `~/.cursor/skills`.

```sh
uv run ai-skills-engine install --from file:dist/artifacts --scope user -a cursor \
  --bundle review --exclude capability:lgtm-hq/review:skill/greptile -y --dry-run
```

If the preview matches your selection, install the skills and check the receipt.

```sh
uv run ai-skills-engine install --from file:dist/artifacts --scope user -a cursor \
  --bundle review --exclude capability:lgtm-hq/review:skill/greptile -y
uv run ai-skills-engine doctor -a cursor
```

A local build reports `attestation=none`. If policy requires signatures,
use an approved signed source.

## Check the selection

Reload Cursor and check that you can invoke `lint`. The review package
should have no `greptile` directory under `~/.cursor/skills`.

The engine saves exclusions and receipts in `~/.config/ai-skills/selection.yaml`
or under `XDG_CONFIG_HOME`. Updates replay exclusions. If a kept capability
requires an excluded one, the error shows the chain. Change the selection
before retrying.

## Claude Code and Cursor plugins

On main, the packaged launcher and source checkout use the same engine for
native skills. Preview one of these routes. For a checkout, replace
`sk install` with `uv run ai-skills-engine install --from file:dist/artifacts`.

```sh
sk install -a claude-code --scope user --mode native-plugin --bundle review --dry-run
sk install -a claude-code --scope project --mode native-plugin --bundle review --dry-run
sk install -a cursor --scope user --mode native-plugin --bundle review --dry-run
```

Omit `--dry-run` to install. Claude Code needs the `claude` CLI and its default
config directory. Run project commands inside the repository. The CLI writes
`.claude/settings.json` there and the engine refuses tracked settings. Cursor
needs local plugin imports enabled. Reload the IDE to pick up the plugin in
`~/.cursor/plugins/local`. Cursor does not load a project plugin from that
directory under a repository, so the engine refuses that scope.

Use `sk doctor --scope project -a claude-code` to check for `mode=native-plugin`.
Use the same scope with `update`, `remove` and `rollback`. Each project has its
own receipts and journal under the configuration directory. Claude Code can
retain a cache after uninstall. The engine checks its contents before reuse.
Claude Code keeps `disable-model-invocation`. Cursor reports and omits such
skills and their dependents because enforcement is unverified. An empty plugin
is refused. Strict provenance requires verified evidence for the host, scope
and mode.

## Codex plugins

Run `sk doctor -a codex` to check the plugin CLI. A successful probe reports
`plugin-capable=true`. The engine still checks policy and the current parity
matrix for the selected skills. The [recorded probe](parity/README.md#codex-native-contract-for-384)
found that Codex could select a user-only skill. Delivery therefore defaults to
`user-explode` today. An explicit `--mode native-plugin` or
`sk doctor --migrate codex` refuses an unqualified selection before writing.
For project scope, see the `repo-materialize` mode in
[ADR 0010](adr/0010-adapters-and-delivery-modes.md).

When qualified, user installs generate a filtered local marketplace under
`~/.ai-skills/marketplaces/codex/ai-skills`. Migration reuses the recorded
catalog and pins, retiring managed loose copies before enabling plugins.
Updates replace changed snapshots. Removal keeps an existing marketplace
registration. If a host command fails, the engine attempts compensation.
Restore any edited files or configuration and run `sk rollback` if recovery
is incomplete. The engine never rewrites Codex configuration directly.

## Report an installed host

Run `sk doctor --report --host cursor --json` to collect
[parity evidence](parity/evidence-format.md#report-and-recheck-a-cell).
Omit `--json` for YAML. The command checks managed files and asks whether the
role fired. Use `--yes` for a noninteractive check. Only a human can confirm
invocation.

## Update, remove or recover

For a packaged installation, upgrade the pinned launcher to change releases.
For a source installation, rebuild after changing revisions. Update reuses
the recorded absolute source path. Replace `sk` below with
`uv run ai-skills-engine` at the checkout root for a source installation.

Preview removal before deleting files.

```sh
sk update --global --bundle review
sk remove --global -a cursor --bundle review --dry-run
```

To remove the package and then undo the removal, run these commands in order.

```sh
sk remove --global -a cursor --bundle review
sk rollback --global
```

Rollback covers the previous generation of the profile, including other hosts
changed in that operation. Save local edits before restoring any recorded bytes.
See [artifact delivery](artifacts.md#consuming-artifacts) for signed sources
and importing existing gateway installations.
