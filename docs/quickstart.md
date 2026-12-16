# Install user skills from a source checkout

Use this route to try Engine v2 before a packaged release. You need Git, uv,
a checkout of main and network access to fill the source cache. Review the
checkout before installing its instructions. Local builds lack release attestations.

## Build and preview

Run these commands at the repository root. The build checks the committed
resolution lock and writes a local catalog to `dist/artifacts`.

```sh
uv run ai-skills-engine lock --fetch
uv run ai-skills-engine build
uv run ai-skills-engine list --from file:dist/artifacts
uv run ai-skills-engine plan --artifacts dist/artifacts
```

Look for `lgtm-hq/review` in the list. The plan reads catalog metadata and
shows policy decisions. It cannot grant permission or start a server.

## Install for one host

This example installs the review package for Cursor without the Greptile skill.
Run it with `--dry-run` first to inspect the selection. Omit that flag to write
to `~/.cursor/skills`.

```sh
uv run ai-skills-engine install --from file:dist/artifacts --scope user -a cursor \
  --bundle review --exclude capability:lgtm-hq/review:skill/greptile -y --dry-run
uv run ai-skills-engine install --from file:dist/artifacts --scope user -a cursor \
  --bundle review --exclude capability:lgtm-hq/review:skill/greptile -y
uv run ai-skills-engine doctor -a cursor
```

Expect a receipt for `lgtm-hq/review` with its digest. An unsigned local build
reports `attestation=none`. Reload Cursor and check that you can invoke `lint`.
If policy requires signatures, use an approved signed source.

The engine saves exclusions and receipts in `~/.config/ai-skills/selection.yaml`
or under `XDG_CONFIG_HOME`. Updates replay exclusions. If a kept capability
requires an excluded one, the error shows the chain. Change the selection
before retrying.

## Update, remove or recover

Rebuild after changing revisions. Update reuses the recorded absolute source
path. Preview removal before deleting files.

```sh
uv run ai-skills-engine update --global --bundle review
uv run ai-skills-engine remove --global -a cursor --bundle review --dry-run
```

To remove the package and then undo the removal, run these commands in order.

```sh
uv run ai-skills-engine remove --global -a cursor --bundle review
uv run ai-skills-engine rollback --global
```

Rollback covers the previous generation of the profile, including other hosts
changed in that operation. Save local edits before restoring any recorded bytes.
See [artifact delivery](artifacts.md#consuming-artifacts) for signed sources
and importing existing gateway installations.
