# ADR 0011: Manifest, provenance, locks, artifacts, transports and trust

- Status: Accepted
- Date: 2026-11-01
- Amended by: [ADR 0012](./0012-vendor-content-policy.md) (vendor content
  policy, accepted 2026-12-18)

## Context

A repository can publish packages, consume vendors and re-export capabilities.
Consumers need reproducible artifacts and provenance that survives copying,
while keeping executable content subject to their own policy. The
[glossary](../glossary.md) defines the shared vocabulary; projection semantics
belong to [ADR 0009](./0009-capabilities-and-parity.md), delivery and recovery to
[ADR 0010](./0010-adapters-and-delivery-modes.md).

## Decision

### Manifest and identity

`ai-skills.yaml` is governed by a JSON Schema and contains `apiVersion`,
`packages`, `vendors` (pinned imports with `include`/`exclude`), explicit
`exports`, `policy` and `overrides`. Importing never re-publishes content;
re-export requires an explicit export. Consumers map vendors without manifests.
A vendor manifest can never grant trust or loosen consumer policy.

Vendor SHA source is a direct, unescaped 40-hex scalar, plain or ordinary
single/double quoted, without escape sequences, folded/block scalars, anchors,
aliases or tags. Manifest loading enforces this before compatibility publication;
native Renovate YAML/JSONata discovery decodes other fields while its updater can
replace exactly one vendor's SHA (owner decision, 2026-11-03,
[#568](https://github.com/lgtm-hq/ai-skills/issues/568#issuecomment-6597021588)).

Vendor `sha` and `branch` strings must be quoted whenever their plain spelling
is read differently by our PyYAML (YAML 1.1) loader and a YAML 1.2 parser
such as Renovate's. Writers preserve the semantic string and quote these
values; validation rejects ambiguous unquoted source before compatibility
publication, without writing any output, and names the field and quoted fix.
This is a general parser-divergence rule, including scientific notation,
YAML 1.2 octal and leading-zero decimal numbers; explicit YAML 1.1 directives
also affect resolution. For example, use
`sha: "1e11111111111111111111111111111111111111"` and `branch: "0o17"`.
Writers escape Unicode line breaks in these fields to preserve the exact string
across both parsers' different line folding rules.
Future divergence cases in these two fields are covered by the same rule.
All other fields retain their existing validation rules (owner decision,
2026-11-03,
[#568](https://github.com/lgtm-hq/ai-skills/issues/568#issuecomment-6601721842)).

#### Amendment: lightweight Renovate manifest test (2026-12-11)

Owner decision, 2026-12-11, following a three-model council review
([#670](https://github.com/lgtm-hq/ai-skills/issues/670)). This supersedes the
requirement for proof with the actual pinned Renovate extractor and updater,
which [#635](https://github.com/lgtm-hq/ai-skills/pull/635) and
[#642](https://github.com/lgtm-hq/ai-skills/pull/642) implemented. That harness
vendored Renovate source snapshots and held five development dependencies at
Renovate's bundled versions. It blocked routine updates, including security
fixes ([#672](https://github.com/lgtm-hq/ai-skills/pull/672)), and has been
removed.

- **Test:** a Bun test evaluates the `customType: "jsonata"` query from
  `renovate.json` against `ai-skills.yaml` with ordinary, current `jsonata` and
  `yaml` packages. It asserts exactly one dependency per vendor whose
  `depName`, `currentDigest` and `currentValue` equal its `repo`, `sha` and
  `branch`. Controls cover reordered fields, other indentation and a vendor
  without `branch`. It also checks the automerge rule's target file, that no
  later rule re-enables automerge, and that every `scalars.json` case marked
  ambiguous really reads differently under a YAML 1.2 parser.
- **Review:** vendor pin updates (`custom.jsonata` on `ai-skills.yaml`) never
  automerge. [ADR 0012](./0012-vendor-content-policy.md) section 6 supersedes
  the human-review requirement. Hold vendor pins until all three
  safeguards land. They are isolated review of changed files as delivered (#745),
  executable frontmatter trust classification (#762) and security exclusions (#755).
- **Branch:** every vendor in this catalog's own `ai-skills.yaml` must declare
  `branch`, so Renovate cannot silently skip one; the Bun test fails and names
  the vendor. The v1 schema keeps `branch` optional for consumer manifests, so
  this is not a breaking schema change. Tag-pinned vendors (`add` without
  `--branch`, `--clear-branch`) stay valid for consumers.
- **Scalars:** the SHA source contract and the `sha`/`branch` quoting rule above
  stay. They are YAML 1.1 versus 1.2 safety rules enforced by the Python loader,
  not a claim about one pinned Renovate release.

IDs are qualified and stable across path and display-name changes. They do not
depend on content hashes. An identity change is a remove plus an add unless
explicitly migrated. Selection follows
[ADR 0001](./0001-plugin-canonical-atomic-selection.md); destination aliases
follow [ADR 0005](./0005-collision-doctrine.md).

### Provenance

Each capability carries its origin and the chain of intermediate publishers;
resource lineage survives copying. Denies match anywhere in the chain, and a
re-exporter cannot override them. A hash match against a publisher's declared
inputs without lineage raises a missing-lineage diagnostic, which fails under
strict policy. This catalog's own CI runs strict.

An independently authored attestation is possible; consumer policy decides
whether it clears that failure. An override never erases known lineage.
Provenance is an authenticated declaration, not a detector. License and notice
obligations propagate through imports and re-exports.

### Locks and artifacts

`ai-skills.lock` is committed deterministic JSON, recording revisions, artifact
and tree digests, lineage, filters, closure, and schema and builder versions.
Receipts in ADR 0010 are its machine-local counterpart. Unknown lock or receipt
versions fail. Individuals without a repository use the consumer profile at
`~/.config/ai-skills/selection.yaml`.

An artifact is a deterministic tarball plus an index, with per-capability
dependency and resource closures and lineage. Bake materializes shared resources
into `_shared/`, rewriting only structurally understood references. A reference
that cannot be rewritten makes its capability `source-unportable`.

The committed tree digest is checked at release, extending the publish-time
artifact decision in [ADR 0007](./0007-publish-time-vendor-bake.md). The lock
commits the digest; bake output remains uncommitted. SemVer advice comes from the
bake diff: removals, broken `requires`, and widened activation or permissions
count as major. The engine, schema and packages are versioned separately.

### Transports and trust

An artifact can arrive through a git marketplace repository, npm (including
private mirrors), a release asset or an offline file. Restricted policy permits
no install-time network bootstrap. Verify attestations when policy requires it.

Lifecycle and integration capabilities are denied by default. The artifact
index keeps the delivered JSON in `executionSurface` for compatibility and adds
`origin` (the first lineage hop) and a deterministic `execSurface`. This contains
`commands` as whole argv arrays, `endpoints`, `events`, `secrets` as variable
names and `launchers` as tool and pinned pairs. Environment and header values
must be `${env:NAME}` references. Hook strings become opaque `sh -c` arguments.
Nothing from a vendor runs during fetch, build, planning or trust evaluation.

Each [consumer grant](../artifacts.md#approving-executable-capabilities) under
`policy.trust.grants` binds `capability`, `origin` and `digest` (the delivered
`treeDigest`). One grant must cover every command, endpoint, event and secret
name. Omitted sets are empty. Argument order, whitespace and empty strings
matter. Missing grants, changed origins, changed bytes and additions yield
`trust-missing`, `trust-origin-changed`, `trust-digest-changed` and
`trust-new-surface` respectively. Unknown schemas or missing metadata fail
closed. Any origin or role veto or `trust: forbid` wins. Vendor trust blocks
are errors.

Validation flags floating `npx`, `bunx`, `uvx`, `pipx run`, `docker run`
and their subcommand aliases as `unpinned-launcher`. Pin packages to exact versions
and images to SHA-256 digests. Unknown launcher options, nested launchers, wrappers
and opaque shell commands also count as unpinned. Shell text requires approval in
full. Both planners recompute launcher classifications from the exact argv arrays
and reject conflicting metadata. Grant creation checks effective policy before
confirmation and again before saving.
`trust.forbidUnpinnedLaunchers: true` rejects these launches even with a grant.

### Commands

| Command                       | Contract                                                                                         |
| ----------------------------- | ------------------------------------------------------------------------------------------------ |
| `init`                        | Create a publishing or consumer manifest/profile.                                                |
| `validate`                    | Validate declarations against the schema and policy.                                             |
| `add`                         | Declare a package or pinned vendor import.                                                       |
| `lock`                        | Record resolved selection in the lock.                                                           |
| `build`                       | Build the artifact offline from locked, locally available inputs.                                |
| `repin`                       | Update pins with a bake diff and advisory SemVer.                                                |
| `plan`                        | Explain author selection or show artifact trust decisions and proposed grants.                   |
| `trust list/grant/revoke`     | Review and manage consumer grants.                                                               |
| `install --dry-run`           | Show the install-plane filter result and adapter plan.                                           |
| `install`, `update`, `remove` | Apply adapter plans under ADR 0010.                                                              |
| `doctor`, `doctor --report`   | Inspect evidence and recorded state; report as in [ADR 0004](./0004-doctor-capability-probe.md). |
| `rollback`                    | Recover the last generation under ADR 0010.                                                      |
| Frozen restore                | Restore locked inputs and selection; fail rather than repin or resolve missing inputs.           |

## Amendment: source scope and artifact-only resources (2026-11-04)

[Owner decision A](https://github.com/lgtm-hq/ai-skills/issues/573#issuecomment-6627648836)
supersedes the earlier re-export comparison scope. An authenticated, verified
re-export is compared with the declared inputs of its actual source publisher.
Recursive source validation performs that comparison before publication. Locally
authored and unbound catalog copies still compare against every declared catalog
input, including unselected files. Equal bytes never establish sibling ancestry.
Origin denies, index authentication and attestation-conflict checks remain in
force; this amendment adds no size, filename, vendor or policy exceptions.

Manifest v1 packages and mapped packages may declare `artifactResources` with
`version: 1`, a `resources` list of explicit `{id, path}` records, and `bindings`
mapping local `role/name` identities to resource ID lists. Each binding enumerates
the complete transitive resource closure for that capability; the engine never
discovers or silently adds dependencies. Directory declarations include their
entire safe tree. Every structural local reference in each projected resource
(CommonMark destinations and declared `x-resource-paths` scalar fields) must
resolve to that capability or a resource in its declared closure.
[ADR 0012](./0012-vendor-content-policy.md) section 3 scopes this closure rule
to functional resources, the files a capability needs in order to work. Links
in vendor documentation that point outside the payload are rewritten to the
pinned upstream URL instead of being bundled. For functional resources,
missing, undeclared and unsafe targets still fail the build, including
references several hops away. Cycles are
permitted only when their complete closure is declared.

Projection feeds the normal inventory, selection, ingestion, lineage, deny and
legal-notice gates, and materializes resources under `<capability>/_shared/`.
The compatibility writer explicitly ignores `artifactResources`. Legacy
registries and `plugins-baked/` retain their bytes and semantics and **do not
deliver these dependencies**. Ordinary `resources`, `extraFiles` and `requires`
retain their existing legacy representability checks. This is a separate
publication contract, not permission to discard ordinary dependencies.

## Amendment: resolution lock v1 (2026-11-04)

Issue #574 implements `ai-skills.lock` as `lockVersion: 1`. Besides `builder`
(`engineVersion`, `artifactFormat`), `vendors` (`id`, `repo`, `sha`,
`sourceDigest`, `filters`) and `packages` (`id`, `version`, `artifactDigest`,
`treeDigest`, `capabilities` with `closure` and `lineage`), it records:

- `manifest.digest` over the canonical parsed manifest, so key order and
  formatting never change the lock, and `manifest.inputsDigest`, the offline
  author-input fingerprint previously committed by `artifact-digests.json`.
- Package `resources` with their index lineage, so standalone and artifact-only
  resources keep authoritative lineage. Closures and lineage are copied from the
  built index and never inferred from equal bytes.

`sourceDigest` hashes a canonical tar of the extracted tree, not the forge
archive. Unknown versions, unknown keys and duplicate keys fail. The source cache,
`lock`/`build` contracts and CI gates are described in
[the artifact contract](../artifacts.md#resolution-lock-and-source-cache) and the
[ADR 0007](./0007-publish-time-vendor-bake.md) amendment.

## Amendment: re-pin on the lock and artifact model (2026-11-05)

Issue #577 implements `repin` on `ai-skills.lock`. It moves one vendor's pin,
resolves the lock, builds every artifact and diffs the old and new artifact
indexes, never artifact bytes or inferred ancestry. The body is deterministic and
carries `<!-- ai-skills-repin vendor=<id> revision=<sha> -->`; a closed, unmerged
PR carrying that marker suppresses only the same vendor and revision. A vanished
mapping path is reconciled only when exactly one path at the new revision has the
same final name and content digest, so the capability ID is unchanged; zero or
several candidates and selectors matching nothing fail closed. Renames come only
from consumer `overrides.migrations` or publisher-local upstream migrations;
identical content at a new ID is reported, never applied. Pin writes obey the
vendor scalar-parity rule above. Automation publishes the regenerated lock but
never the manifest; required manifest edits become action items. Because Renovate
owns the PR description, automation delivers the body as one sticky PR comment,
never as the description. `--skip-declined` reads only the 200 most
recent closed PRs and warns when that window is full. Contributor
usage is in [CONTRIBUTING](../../CONTRIBUTING.md#vendor-re-pin).

## Amendment: executable skill and agent frontmatter (2026-12-21)

Owner decision, 2026-12-21 ([#762](https://github.com/lgtm-hq/ai-skills/issues/762)).
A skill, specialist, workflow or instruction whose YAML frontmatter declares
`hooks`, `mcpServers`, `permissionMode`, or a `tools`/`allowed-tools` grant
naming anything beyond local read-only tools (`Read`, `Glob`, `Grep`, `LS`,
`NotebookRead`, `TodoRead`, `TodoWrite`, `AskUserQuestion`) is a trust-gated
executable surface. Key matching ignores case, whitespace, `-` and `_`. Shell,
file writes, subagents, MCP tools, wildcards and unknown tool names count as
privileged. So do `WebFetch` and `WebSearch`: under prompt injection a URL or
query can carry workspace data out.

A tool grant is a YAML list or a string of specs separated by commas,
whitespace or both, as in `Read(./src/**) Bash(git:*)`. Each spec is a name
with an optional balanced parenthesized scope. Every character must belong to
a spec or a separator, and every spec name counts.

An `mcpServers` value is a mapping of named servers or a list mixing server
name references, named inline servers (`{name: {command: ...}}`) and direct
definitions. Commands from every inline server join the surface, so
`forbidUnpinnedLaunchers` applies to them.

Its index record carries `origin` and an `execSurface` with a `frontmatter`
list of each gated key and its canonical JSON value, plus the commands,
events, endpoints and secret names of hooks and servers declared in the
standalone shape. Classification reads the delivered bytes. A consumer grant
for that capability must cover every `frontmatter` entry and match its origin
and `treeDigest`; the refusal codes above apply unchanged. Install checks each
delivered `SKILL.md` again against its record. Instruction-only definitions
carry no surface and install without a grant.

Frontmatter parsing fails closed: a byte order mark, an unclosed or indented
fence, invalid YAML, unsafe YAML tags, duplicate keys (also after normalization),
non-string keys, a non-mapping root, YAML merge keys, tool grants that are not
strings, tool grant strings with empty entries, unbalanced scopes or text the
tokenizer cannot consume, and `mcpServers` entries of any other shape fail the
build. Line endings are normalized first. A `...` closing fence counts as
unclosed. The legacy plane has no grant step, so its bake refuses an agent
with gated or malformed frontmatter and skips (wildcard) or refuses (explicit)
such a skill.

## Consequences

- Publication and consumption share a reproducible contract without inheriting
  vendor authority.
- These contracts follow the Accepted bundled-Python engine and thin TypeScript
  launcher decision in
  [ADR 0008](./0008-engine-runtime-build-and-install-planes.md), preserving its
  build/install boundary. No additional deployment measurement is implied.
