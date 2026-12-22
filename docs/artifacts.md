# Deterministic capability artifacts

The Python build plane owns resolution. The artifact writer consumes the same
inventory, selection and provenance results as `plan`. An invalid selection cannot
publish an artifact. Nothing in a vendor tree is executed.

```sh
uv run ai-skills-engine lock            # resolve changed inputs, fetch missing sources
uv run ai-skills-engine lock --check    # no writes; fail if the lock is stale
uv run ai-skills-engine lock --fetch    # populate the cache for the existing lock only
uv run ai-skills-engine build           # offline: lock + cache -> dist/artifacts/
uv run ai-skills-engine bake artifacts --vendor-tree vendor=../pinned-vendor
```

`ai-skills-engine build` is the frozen, reproducible build described under
[Resolution lock and source cache](#resolution-lock-and-source-cache).
`bake artifacts` is an explicit-input development writer: it builds from the
manifest and locally supplied snapshots and never reads, writes or fetches for the
lock. `--vendor-root` is an equivalent spelling of `--vendor-tree`; nested inputs
use slash-qualified aliases, for example `publisher/upstream=../upstream`.
Supplied inputs are declarations of locally available pinned snapshots, with the
same assurance boundary as inventory and plan. No path runs vendor hooks, package
installers or scripts.

Artifacts are emitted into `dist/artifacts/`, atomically replacing the previous
complete generation. `--output` selects another destination. The compatibility
`plugins-baked/` tree and its existing bake/check commands retain their format.
The compatibility baker also accepts `--vendor-tree ID=PATH`.

Each qualified package `publisher/package` has a `publisher--package.tar` and
`publisher--package.tar.sha256`. Double hyphens cannot occur in manifest ID
segments, so this encoding distinguishes publishers without collisions. Each tar
contains its package's selected capabilities and their complete hard dependency
closure, including capabilities from other packages. `index.json` at the output
root inventories the complete selected catalog. Each tar has its own index with
`rootPackage` identifying the primary package and inventories of the actual
capabilities included in that tar.

`schemas/artifact-index.v1.schema.json` is canonical. Package synchronization
generates the Python resource and npm schema copy. The writer validates against
its installed resources, resolving the existing lineage schema locally, without
fetching schemas. `artifactFormat`, manifest `apiVersion`, engine version and
package versions are separate. Local package versions come from `pyproject.toml`
or `x-version`, with `0.0.0-local` for unversioned local inputs; vendor versions use
the existing pin-derived version function.

A capability lives at `packages/<publisher>/<package>/<role>/<id>/`. Its index
contains its source and output tree digests, direct `requires` and `related`,
precomputed sorted closure membership, SCC units, host attributes and names,
resource copies, complete lineage, legal obligations and portability losses.
Closure includes the capability itself. Singleton SCCs are also explicit units.
A capability or standalone resource whose origin publication has no manifest
records `"identity": "consumer-asserted"`: a consumer mapping, not the upstream,
asserted that identity.
Soft edges never expand selection. Consumer exclusions, origin denies, roles,
identity migrations and collision decisions retain the selection engine's rules.

Package inventories also contain standalone selected resources under
`packages/<publisher>/<package>/resource/<id>/`. A package containing only pulled-in
resources receives its own tar. Capability-local resource copies remain the
projection inputs; standalone copies preserve the complete resource inventory.

Resources declared by each capability are copied into that capability's
`_shared/<resource-publisher>/<source-relative-path>`. Resources already inside
the capability stay there. Resources from one publication retain their relative
layout, so sibling script/data dependencies survive copying. Every capability
gets its own copies and resource lineage; the builder never deduplicates equal
bytes across capabilities. Source digests and chains are retained alongside
output digests after reference rewriting.

Only CommonMark destinations and explicitly declared scalar fields are rewritten.
The CommonMark parser must prove each candidate's role by reparsing the edited
source. Prose, fences, code spans, link labels and titles retain their bytes.
Unsupported or demonstrably unrewritable references record `source-unportable`
with reasons for `user-explode` and `repo-materialize`. This is a static source
assessment, never a claim of host parity. It cannot prove arbitrary script
behavior. Portable capability roots pass the ADR 0006 link checker in isolation.

Vendor Markdown follows one more rule (ADR 0012 section 3). A relative link or
image in a vendor capability's own files, including an HTML `<a href>`,
`<img src>` or `<img srcset>` URL, whose target is outside its payload and not
a declared resource, is rewritten to the upstream URL at the pinned commit:
`https://github.com/<owner>/<repo>/blob/<sha>/<path>` for a file, `tree/` for a
folder and `https://raw.githubusercontent.com/<owner>/<repo>/<sha>/<path>` for an
image. A leading `/` resolves from the repository root, fragments and queries are
kept and path segments are percent-encoded. Destinations continued on a
blockquote or list line are found like any other. These are left as upstream
wrote them and reported, and inventory warns with
`inventory.dead-upstream-link`:

- a target missing at the pin (`missing`) or above the repository root
  (`outside-repository`);
- a `tel:` or `ftp:` destination (`other-scheme`);
- a rewrite the parser cannot prove (`unrewritable`).

The engine accepts `http:`, `https:`, `mailto:` and `data:` as remote schemes.
Only `tel:` and `ftp:` are also allowed in vendor links. Any other scheme,
backslash or NUL byte fails the build. These checks run before host expansion.
Safe destinations containing `${...}` are left unchanged and unreported.
First-party content and declared resources keep the strict rule.

Each affected capability records `links` in the index: per file, the source
digest, every rewritten destination (`original`, repository `target`, `kind`,
`result` and `targetDigest`, the target's content digest at the pin) and every one
left as written (`original`, `target`, `reason`). `NOTICE.md` adds a "Modified
files" line for each origin with rewritten links. Re-pin compares capabilities by
source digest and these records, so a pin move that changes no source byte and no
target reports the capability as unchanged even though its URLs changed. A
target whose content changed is listed under "Link target changes". `lock`
prints the rewritten and dead counts, and the CI lock job adds both lists to its
job summary.

Declare scalar fields with the capability/resource extension `x-resource-paths`:

```yaml
x-resource-paths:
  config.json: ['/script', '/files/0']
  SKILL.md: ['/metadata/helper']
```

Pointers follow RFC 6901. JSON/YAML pointers address the file root; Markdown
pointers address frontmatter. Files must belong to the declared payload. Ordinary
string scalars are supported; aliases, anchors, tags and block scalars receive a
portability diagnostic. Rewrites change only scalar spans, preserving neighboring
source. These declarations never create a resource or dependency edge. A value
starting with `letters:` or `//` is read as a URL: remote URLs stay unchanged and
other schemes are rejected, so spell a colon-bearing filename as `./notes:v1.md`.

`NOTICE.md` and `LICENSES/<percent-encoded-origin>.txt` cover only ancestry present
in the tar, including resource origins and every re-export hop. Available root,
payload and ancestor license/notice texts propagate verbatim. The known generated
catalog NOTICE is regenerated for shipped origins; authored notice text is kept.
Missing declared license metadata/text remains `NOASSERTION`; the builder does
not invent a license grant. Legal files receive bounded reads and ingestion
content checks before publication.

Tar entries are sorted PAX records. Files use inventory's canonical 0644/0755
modes; directories use 0755. uid/gid/mtime are zero, owner names empty and extended
times absent. Sidecars identify the SHA-256 of the **uncompressed** tar. That digest
never appears in either index; it cannot include itself.

## Resolution lock and source cache

`ai-skills.lock` is committed JSON with sorted keys, 2-space indentation and a
trailing newline. It contains no timestamps, absolute paths, usernames or
hostnames. It records everything needed to rebuild the artifacts byte for byte:

```json
{
  "lockVersion": 1,
  "builder": { "engineVersion": "0.30.9", "artifactFormat": 1 },
  "manifest": {
    "apiVersion": "ai-skills.dev/v1",
    "digest": "sha256:…",
    "inputsDigest": "sha256:…"
  },
  "vendors": [
    {
      "id": "anthropics",
      "repo": "anthropics/skills",
      "sha": "…",
      "sourceDigest": "sha256:…",
      "filters": { "include": [], "exclude": [] }
    }
  ],
  "packages": [
    {
      "id": "anthropics/document-skills",
      "version": "…",
      "artifactDigest": "sha256:…",
      "treeDigest": "sha256:…",
      "capabilities": [{ "id": "…", "closure": ["…"], "lineage": [] }],
      "resources": [{ "id": "…", "lineage": [] }]
    }
  ]
}
```

- `manifest.digest` hashes the canonical JSON of the parsed `ai-skills.yaml`, so
  reordering YAML keys or reformatting does not change the lock.
  `manifest.inputsDigest` fingerprints the declared local payloads, legal files,
  `pyproject.toml` and builder sources; it is the offline checkout drift gate.
  Any edit to `pyproject.toml` (including a Renovate dependency bump),
  `src/ai_skills_engine/` or `schemas/` therefore changes it: run
  `ai-skills-engine lock` and commit the regenerated lock with that change.
- `vendors` lists every pinned import, including nested slash-qualified pins.
  `filters` records the import's `include` and `exclude` selectors and, only
  when the import has path exclusions, their paths under `excludePaths`, so a
  selector and a path never read alike. A path exclusion's reason is left out
  of `filters` and of `manifest.digest`, so editing only a reason never makes
  the lock stale.
  `sourceDigest` is the SHA-256 of a canonical uncompressed tar of the extracted
  tree (sorted PAX entries, 0644/0755 file modes, link targets verbatim, no
  owners or times), never of the forge's compressed archive.
- `packages` carries each package's external tar digest and tree digest. Each
  capability's sorted `closure` (capabilities and resources) and its `lineage`
  chains are copied verbatim from the built index. Standalone resources,
  including artifact-only `_shared` resources declared in the index
  `resources[]`, carry their index lineage. Equal bytes never establish lineage.

Reading is strict: an unknown `lockVersion`, an unknown key, a duplicate key or a
malformed value fails with a specific message and is never read on a best-effort
basis. `build` and `lock --check` also require the canonical byte encoding.

The source cache lives at
`${AI_SKILLS_CACHE:-${XDG_CACHE_HOME:-~/.cache}/ai-skills}` (a relative
`XDG_CACHE_HOME` is ignored). It holds `sources/sha256-<digest>.tar` canonical
source trees plus `refs/<owner>/<repo>/<revision>`, which maps each pinned
revision to its digest. Every read re-verifies the digest, and a corrupted entry
fails with its own message instead of being refetched silently. Writes go to a
temporary file, are fsynced and then renamed, so concurrent CI jobs can share a
cache. Acquired trees pass the existing structural ingestion checks before they
are stored, and cold and warm paths extract the same canonical bytes. The
compatibility vendor bake and `inventory --fetch-vendors` read pinned trees
through the same cache.

- `lock` re-resolves only manifest entries whose repository, SHA or filters
  changed and never moves an existing pin; `repin` moves pins (see
  [Vendor re-pin](../CONTRIBUTING.md#vendor-re-pin)). Unchanged pins
  must reproduce their locked `sourceDigest`. It fetches missing sources (or
  uses `--vendor-tree ID=PATH` snapshots), rebuilds all packages in private
  scratch and rewrites the lock only when its bytes change. A supplied snapshot
  is cached by digest only and records no `repo@sha` ref. Locked `lock --check`,
  `lock --fetch` and `build` runs still find it through the locked digest, but a
  later `validate` needs `--vendor-root` again, and `inventory --fetch-vendors`
  fetches the pin from GitHub rather than trusting the snapshot.
- `lock --fetch` fills the cache for the existing lock only, verifying each
  fetched tree against its `sourceDigest`.
- `lock --check` writes nothing. It fails on a builder, manifest or local-input
  change, then rebuilds from the cache alone and compares the complete lock.
  `--check --inputs-only` stops after the offline checks and needs no sources;
  `scripts/validate.sh` runs it.
- `build` works offline from the lock and cache. It refuses a stale lock and any
  missing or corrupted cache entry, naming the vendor and the `lock --fetch` fix.
  It replaces `dist/artifacts/` only when every rebuilt digest equals the lock.
  Network access during `build` is a bug.

CI's lock gate runs `lock --fetch`, `lock --check` and `build`. The release
job runs the input check and one frozen build, which compares every rebuilt
`artifactDigest` with the committed lock before attestation. The build
ignores machine-local install receipts. Managed user delivery can import
[previous gateway ownership](#installing-a-pinned-distribution).

`recommend_semver(before, after)` returns a `SemverAdvice` record with `level` and
sorted `reasons`. Removals, broken hard dependencies and widened invocation,
activation or permissions recommend major; additions minor; content/metadata
changes patch; equal capability inventories none. Unknown permission/activation
changes are conservatively major because literal comparison cannot prove
arbitrary pattern containment. Advice does not reject a build or enforce a bump.

`tests/fixtures/artifacts/golden/` contains a complete consumable tar, sidecar and
catalog index built from the adjacent synthetic `source/` publication. Its cycle,
shared copies, invocation restriction, structural rewrites and source portability
losses are inputs for downstream verification/filtering tests in #578.

## Consuming artifacts

These instructions cover Engine v2. The
[v0.33.0 gateway](legacy-v1.md) uses different flags. For a walkthrough,
follow the [user quickstart](quickstart.md).

`ai-skills-engine install` and `update` (`src/ai_skills_engine/install/`) consume
an artifact directory (`--artifacts DIR` or `$AI_SKILLS_ARTIFACTS`). They read
the indexes, tars, optional repository lock, consumer profile and policy sources
below without resolving new dependencies. The install package imports nothing
from inventory, selection, the source cache or the artifact writer.

```sh
sk install --exclude capability:lgtm-hq/other:skill/jira \
  --deny-origin github.com/example/vendor-x -a codex -y --global
sk install --global -a codex --frozen -y  # verify pins without writing
sk update --global                       # replay the profile
```

- **Verify.** Each selected `publisher--package.tar` is hashed (SHA-256 of the
  uncompressed tar) and compared with its pin. The pin comes from the profile,
  then `<repo>/ai-skills.lock` `artifactDigest`, then `--digest
[PACKAGE=]sha256:HEX`, then the published `.sha256` sidecar (first install).
  A `--digest` that contradicts the winning pin is an error. `update` skips the
  profile pin because it exists to move pins. `--frozen` accepts only profile or
  lock pins, refuses new selectors and never writes. The catalog and each
  tar's own `index.json` are validated against the packaged schemas. An unknown
  `artifactFormat` gets its own diagnostic; unknown fields fail the schema.
  Filtering reads only the verified tars' embedded indexes.
- **Subtract.** `kept = inventory - excluded packages - excluded capabilities -
denied origins`, using qualified IDs only. Resources are kept as dependencies
  of kept capabilities, as the builder selects them. `--bundle` (alias
  `--skill`) selects a whole package artifact by ID. A short ID must
  name exactly one package. `--vendor` selects every package from a publisher.
- **Closure.** A kept capability whose precomputed closure, including its own
  `_shared/` copies, meets the removed set fails. The message walks embedded
  `requires` edges for the chain and lists the extra `--exclude` values that
  make the selection valid.
- **Deny.** An origin (exact, or a prefix ending in `*`) matches any hop of any
  lineage chain of a capability or resource copy, at any depth. Rules carry
  their source. Organization policy and `--deny-origin` use the same matcher.
- **Fail closed.** Missing lineage, a closure ID absent from the merged
  inventory, artifacts that disagree about one ID, or a catalog that disagrees
  with a verified tar stop the command before any write.

The profile `~/.config/ai-skills/selection.yaml` (or an absolute
`$XDG_CONFIG_HOME/ai-skills/`) holds `apiVersion: ai-skills.dev/selection/v1`,
`artifacts` (one pin per package), `exclude` (`{capability: ID}` or
`{package: ID}`), `deny` (`{origin: LOCATOR}`) and `modes` (a preferred delivery
mode per host). An optional `policy` block can restrict these preferences.
Reading is strict, and writes go to a temporary file that is renamed into
place. An exclude, persisted or new, that matches nothing in the
catalog fails with its name, and so does a recorded package missing from it.

### Installing a pinned distribution

Use a [pinned launcher](../README.md#install) with its matching catalog and
platform runtime. For offline installation, obtain the release assets,
including `catalog.tgz`. Version `1.4.0` below illustrates the pin format only.

Install `@lgtm-hq/ai-skills` globally at the exact published version with
Bun or npm and `--ignore-scripts`. Keep optional dependencies enabled.
The launcher requires matching versions of `@lgtm-hq/ai-skills-artifacts`
and the platform package. A private mirror must carry all three.

```sh
sk list
sk install --global
sk install --global -a cursor --bundle git-pr -y
sk update --global
sk rollback --global
```

The picker shows installed and target versions. A default-source update uses
the installed launcher's pinned version. Upgrade that package to select a new
release. Explicit sources retain their exact ref, including absolute file
paths, until an explicit `--from` changes the source. When multiple release
sources are recorded, update them separately with `--bundle`. The profile
records host, mode, scope, policy fingerprint and owned file hashes. Local
edits stop replacement. Rollback restores the previous generation or recovers
an interrupted transaction. Profile-only pins cannot authorize managed updates.

Managed delivery supports `user-explode` for Cursor, Claude Code, Codex and
Copilot. On upgrade, `sk update --global` or `sk install --global` imports the
selected packages from `~/.ai-skills/state/user/receipt.json` (or the user
receipt under `AI_SKILLS_STATE_DIR`). Only when that receipt is absent does
the engine read the v2 `~/.ai-skills/lock.json`. It checks host roots and file
hashes, then replaces owned links to `~/.agents/skills` with host-local copies.
It leaves the shared store and gateway records intact. The profile records
completed imports in `gatewayImports` so removal cannot revive a stale claim.
If a hash differs, save local edits and restore the recorded bytes before
retrying. Use the previous gateway for native registration, project delivery,
adoption, repair and unsupported modes.

Managed delivery writes skills on every host. Specialists land only where the
host's `user-explode` specialist cell is supported, today Cursor, as
`~/.cursor/agents/<name>.md` with name, description and body, where `<name>`
is the last segment of the capability ID whatever the source file was called.
Every installed package whose artifact carries a specialist claims its file on
that package's hosts, so the file stays until the last claiming package is
removed. Other roles have no managed target. On a host without a target, the
capability and every kept capability whose closure requires it are left out on
that host. A host only reports omissions from the packages installed on it. The report
lists them under `omitted` (`omit` lines in text output) with the reason, and
the rest of the package still installs or updates. Cursor also omits a
specialist with tool restrictions or an execution surface, since its agent
format cannot carry them.

Use `sk remove --global -a cursor --bundle git-pr --dry-run` to preview a
removal. Omit `--dry-run` to commit. Omitting the package selects all managed
packages for that host. Omitting the host selects every host of the named
package. Missing or edited files stop the entire operation. Rollback restores
the prior files and profile, including original gateway links on import.
Native marketplace consumers use the generated git repository separately.

```sh
sk install --global -a codex --from npm:@lgtm-hq/ai-skills-artifacts@1.4.0 -y
sk install --global -a cursor --from release-asset:lgtm-hq/ai-skills@v1.4.0 -y
sk install --global -a cursor --from git:https://git.example.org/team/skills.git@v1.4.0 -y
```

For offline use, verify `SHA256SUMS` and the runtime attestation before
executing the runtime. Extract only the matching platform in a fresh directory.
On Windows use `package/python/python.exe`. No system Python, uv, Node or Bun
is needed for direct execution.

```sh
sha256sum --check SHA256SUMS
tar -xzf ai-skills-linux-x64.tgz
package/python/bin/python3 -I -B package/engine/__main__.py install --global -a cursor --from file:. -y
```

A local npm install is the fallback. Substitute the current platform.

```sh
npm install --global --ignore-scripts --offline --no-audit --no-fund ./catalog.tgz ./ai-skills-linux-x64.tgz ./launcher.tgz
```

Bun local archive selection is evidence only
([upstream issue](https://github.com/oven-sh/bun/issues/47640)).
Both clients are required for registry installations.

### Offline attestation

Keep the Sigstore sidecar next to each tar as `<package>.tar.sigstore.json`.
The engine checks each selected tar's bytes and takes its publishing origin
from the final lineage hop of its root package. The offline Sigstore helper
authenticates the certificate, issuer, workflow SAN, source repository and
signed SLSA subject against those bytes and the named checksum sidecar.
A re-export needs its own publisher identity, even when its package ID still
names the upstream publisher.

```yaml
apiVersion: ai-skills.dev/policy/v1
attestation:
  required: true
  identities:
    - origin: github.com/lgtm-hq/ai-skills
      issuer: https://token.actions.githubusercontent.com
      san: 'https://github.com/lgtm-hq/ai-skills/.github/workflows/release-artifact.yml@refs/tags/v*'
```

Any source can require provenance. Every supplied identity list must match.
An empty list permits no signer. The SAN accepts an exact value or a trailing
`*`. With no identity list the default signer is the release workflow above.
To install signed packages from origins other than `github.com/lgtm-hq/ai-skills`,
configure a matching `attestation.identities` entry even under `required: false`.
Set `trustedRoot` on an identity or its enclosing `attestation` block to an
absolute path to a trusted Sigstore root JSON file or the JSONL output of
`gh attestation trusted-root`. Provision it separately from the artifact.
Private GitHub roots use signed timestamps in place of public logs.
An unreadable or stale root fails verification. Refresh the installed
snapshot by upgrading the gateway or provision an updated policy root.

A missing optional sidecar records `attestation: none`. A valid one records
`verified`. An invalid sidecar always stops install or update before writes.
The profile's `receipts` mapping commits each package's digest and attestation
with its pin in one atomic rename. `sk doctor` reports the last recorded state,
or `unknown` for pre-attestation pins. Receipts never authorize a later install.
The legacy unsigned catalog cannot satisfy required provenance.

The native package contains the offline verifier next to its interpreter.
Registry, git and release downloads require signed subjects matching the
pinned tag. Local development files without signatures obey the consumer's
attestation requirement. A managed update cannot discard verified provenance.

### Organization policy

`network` narrows from `any` through `artifact-only` to `none`.
`transports.allow` lists intersect. Under `none`, only local bytes are eligible.
Under `artifact-only`, only the selected artifact transport can use the network.
The launcher has no update checker, GitHub API client or runtime downloader.
Explicit npm retrieval uses a configured HTTPS registry URL from `.npmrc` or
`bunfig.toml` and conventional tarball paths. For authenticated mirrors use
the client's normal global installation and the local default source.

Install and update read the system file (`/etc/ai-skills/policy.yaml` or
`%ProgramData%\ai-skills\policy.yaml`), the file named by `AI_SKILLS_POLICY`,
the consumer repository's `ai-skills.yaml` policy block and the profile's
`policy` block, in that order. Vendor manifests supply no policy. Missing
defaults impose no restrictions. An unreadable or malformed policy, unknown
version or key, or missing explicitly named file stops the
command. The [policy schema](../schemas/policy.v1.schema.json) applies to
standalone files and profile blocks. The repository block can omit the policy
version and also accepts existing manifest fields.

```yaml
apiVersion: ai-skills.dev/policy/v1
hosts:
  cursor: { modes: [repo-materialize] }
  claude-code: { modes: [native-plugin, user-explode] }
roles: { allow: [skill, workflow, specialist, instruction] }
vendors:
  allow: [github.com/lgtm-hq/ai-skills, github.com/example/*]
  deny: [github.com/example/vendor-x]
transports: { allow: [file] }
provenance: { strict: true }
```

Every allow-list must match. An empty list allows nothing. Denials accumulate
and any `strict: true` requires lineage. The engine checks the transport before
opening the artifact directory (`file`), checks every origin in every lineage
chain and drops disallowed roles before checking dependency closure. A
capability that arrives by default (a whole vendor or package) and requires a
disallowed role is left out too, with a warning that names the blocked
capabilities and each `policy.roles` rule that blocks them. Install always
selects whole packages, so this always applies there. A capability your
manifest includes by its exact ID still fails the plan with
`selection.required-unsupported`, even when a broader selector also matches it. Artifact
v1 always requires lineage. The legacy gateway checks the package origin and
skill role and refuses strict installs because its catalog lacks lineage.
The manifest's `provenance.mode` independently controls build diagnostics.

The policy schema describes more modes than the managed launcher can deliver.
For example, the Cursor policy above permits only project files, so the
launcher refuses a managed Cursor install. Use `sk doctor -a cursor` to see
the user mode and recorded artifact attestations. It does not probe host
settings, migrate installations or repair files.

[TypeScript gateway scope checks](legacy-v1.md#changes-since-v0330) apply to
the adapter code only. Cursor's local import setting has no verified on-disk
detector. Use system policy for enforced restrictions.

### Approving executable capabilities

Lifecycle hooks and integration servers require explicit consumer approval.
So do skills and agents whose frontmatter declares `hooks`, `mcpServers`,
`permissionMode` or a privileged `tools`/`allowed-tools` grant (anything
beyond local read-only tools, so `WebFetch` and `WebSearch` count); their grant
lists the gated keys under `frontmatter`
([ADR 0011](adr/0011-manifest-provenance-locks-artifacts-trust.md#amendment-executable-skill-and-agent-frontmatter-2026-12-21)).
Instruction-only skills and agents need no approval.
Rebuild older indexes containing these roles to supply the required
`origin` and `execSurface` fields. Existing skill-only indexes remain valid.
Review the local catalog with `sk plan --artifacts DIR`. The command reads
`index.json` without executing commands or contacting endpoints. It shows
new entries and a pasteable repository policy for each missing or stale grant.
Install and update independently check the verified embedded index. Missing
or stale grants leave the capability `policy-blocked`.

```sh
sk plan --artifacts dist/artifacts
sk trust grant acme/tools:integration/github --artifacts dist/artifacts --target repo
sk trust list
sk trust revoke acme/tools:integration/github --target repo
```

The packaged catalog or `AI_SKILLS_ARTIFACTS` can supply the directory.
Grant shows the exact arguments, launcher pins, events, endpoints and names
of referenced secrets before asking for confirmation. The default target is
`profile` in the local selection file. Use `--target repo` for the consumer
manifest or `--target org` for the file named by `AI_SKILLS_POLICY`. Revoke
removes approvals only from that target. List shows all sources.

```yaml
policy:
  trust:
    forbidUnpinnedLaunchers: true
    grants:
      - capability: acme/tools:integration/github
        origin: github.com/acme/tools
        digest: sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
        commands:
          - [npx, '@acme/github@1.2.3']
        endpoints: []
        events: []
        secrets: [GITHUB_TOKEN]
```

Replace the example digest with the delivered capability's `treeDigest`.
Standalone policy and profile policy use `apiVersion: ai-skills.dev/policy/v1`
alongside `trust`. Any `trust: forbid`, disallowed role or denied origin
overrides all grants. A vendor manifest containing a trust block fails
validation. Keep consumer grants out of published vendor manifests.

### Installing hooks and MCP servers

Declare a lifecycle directory containing `hooks.json` and the scripts it uses.
The directory has one digest. This example runs a script when a session starts.

```json
{
  "event": "session-start",
  "command": ["bash", "${CAPABILITY_ROOT}/start.sh"],
  "blocking": false,
  "timeoutSeconds": 10
}
```

The other events are `prompt-submit`, `pre-tool`, `post-tool` and `stop`.
A tool hook may include a `matcher`. Use a bare interpreter or invoke a script
directly. File arguments must start with `${CAPABILITY_ROOT}/` and stay inside
the directory. Validation rejects absolute paths and traversal.

An integration can declare a local command or an HTTP endpoint. For HTTP,
set `transport` to `http` and supply `url` in place of `command`. Reference
secrets by environment variable name. The installer never expands them.

```json
{
  "server": "example",
  "transport": "stdio",
  "command": ["example-cli", "serve"],
  "env": { "EXAMPLE_KEY": "${env:EXAMPLE_KEY}" }
}
```

For a mapped vendor package, set `lifecycle: hooks/hooks.json` and
`integration: .mcp.json` relative to the vendor root. The importer translates
Claude command hooks and named MCP servers. The compatibility bake stores
declared payloads under `capabilities/` so a host cannot auto-load them
before approval. Fetch, bake and install never run a payload.

| Host        | User files                                      | Project files in the TypeScript gateway     |
| ----------- | ----------------------------------------------- | ------------------------------------------- |
| Claude Code | `~/.claude/settings.json` and `~/.claude.json`  | `.claude/settings.json` and `.mcp.json`     |
| Cursor      | `~/.cursor/hooks.json` and `~/.cursor/mcp.json` | `.cursor/hooks.json` and `.cursor/mcp.json` |
| Codex       | `~/.codex/config.toml` for MCP                  | Unavailable                                 |

The managed launcher uses user scope. The gateway can include registrations in
Claude Code and Cursor user plugins. Managed Codex native plugins require an
explicit mode for MCP. Discovery alone does not establish invocation. Consult
the [parity matrix](parity/matrix.yaml) for qualification. The gateway lacks
adapters for Codex hooks and project-level Codex MCP servers.
A host that cannot preserve a matcher or veto behavior
gets a `partial` result. The installer omits that capability and never maps it
to a different event. Strict projection rejects unverified or lossy routes.

A conflict stops installation and prints a decision you can add to the
consumer's `ai-skills.yaml` or selection profile. For example, to keep a local
server and install a second one under another name, use the following rule.

```yaml
overrides:
  config:
    - target: { host: cursor, kind: mcp-server, key: example }
      capability: acme/tools:integration/example
      resolution: rename
      alias: tools-example
```

Use `keep-existing` without an alias to skip a registration. Use
`replace-owned` only for an entry that still matches an ai-skills receipt.
Hooks use `kind: hook` and the host event name as the key. A hook cannot be
renamed. Update replays the same decisions.

Receipts record the file, server key or event and registration fingerprint,
capability, written hash and previous hash. Removal and rollback preserve
edited entries and report drift. Rollback skips each changed registration
and continues with the remaining keys and files. Crash recovery uses the same
checks. The journal stores only the managed changes to shared host files,
so unrelated settings stay in place even when the host rewrites them.

Rollback restores hook registrations and MCP servers at their saved list
positions in JSON. Codex restores a TOML table after its previous neighbour,
before its next neighbour if the previous one is gone, or at the end if both
are gone. Adding a user entry can shift a restored entry by one place.
Unrelated edits do not count as drift. If removal
keeps an edited payload, move the named file aside before reinstalling.
Cursor can reuse a plugin directory containing only `mcp.json` and
`hooks/hooks.json`. Your own entries remain protected in both files.

## Host envelopes

`ai-skills-engine generate` derives every host plugin envelope and marketplace
from an artifact index and a kept-capability set; see the ADR 0002 amendment.
`--index dist/artifacts/index.json --output DIR` writes a built envelope tree,
with `plugins/<name>/` envelopes and Claude, Cursor and Codex marketplaces, for
every exported package. `--exclude CAPABILITY_ID` and `--host` filter that tree.
The rules are `schemas/envelope-rules.v1.json`; `tests/fixtures/envelopes/`
holds its goldens. The tree contains envelopes only: the install plane places
each kept capability's payload under `skills/` or `agents/` beside them. Codex
has no repo-root slice projection: Codex copies the whole tree at `source.path`,
so its repo-root marketplace lists no package. The built `plugins/<name>/` trees target
Codex native delivery. Managed installs still use user skill files.
Without `--index`, built output covers only
the publisher's own packages and prints a note naming any exported vendor
packages it omits.
