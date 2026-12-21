# ADR 0012: Vendor content policy

- Status: Accepted
- Date: 2026-12-18
- Amends: [ADR 0006](./0006-vendor-bake-safety.md) (vendor bake safety),
  [ADR 0011](./0011-manifest-provenance-locks-artifacts-trust.md) (manifest,
  provenance, locks, artifacts, transports and trust)

## Context

ADR 0006 called the bake "a curation contract, not a mirror" and required every
internal reference to resolve inside the plugin. The ADR 0011 amendment of
2026-11-04 added `artifactResources` with a complete transitive closure.
Together they turned one vendor's README links into 187 lines of manifest that
bundled an installer, CLI source and files under a different license, and a
later upstream reorganisation blocked that vendor's update. The legacy plane
avoided the same problem by dropping every skill README. The ADR 0011 amendment
of 2026-12-11 required a person to review every vendor pin update; nobody is
assigned to do that, so pins stall.

The owner's position: ai-skills distributes what vendors publish. It does not
edit their content or pick parts of it. If a vendor is unsafe, the vendor goes,
whole.

## Decision

### 1. Distributor, not editor

Per vendor, ai-skills decides the pin, the declared slice (which roots and which
roles) and the license. Inside a declared slice, ai-skills delivers everything
the vendor offers, each item in its own role: skills, agents, MCP servers, hooks,
instructions, workflows, scripts, and the interdependent files those items need
to work. Each skill ships with its README. Nothing is removed for preference.

Executable surfaces stay governed by the trust policy in ADR 0011. They are
denied by default and run only after a consumer grants them. They are delivered,
not dropped. Until the adapters for a role exist, the coverage report lists its
items as present upstream and not yet deliverable.

This replaces the sentence "Bake is a curation contract, not a mirror" in ADR 0006.

### 2. Permitted changes to vendor bytes

Only changes that are mechanical, identical for every vendor, a pure function of
the manifest and the pinned commit, and recorded in the artifact index:

- identity normalisation and collision renames
  ([ADR 0005](./0005-collision-doctrine.md));
- relocation of declared resources into `_shared/` (ADR 0011);
- link rewriting under section 3.

No per-vendor or per-file hand edits. No change that depends on an earlier pin,
on the network at build time, or on a model.

### 3. Links and READMEs

Both delivery planes check every vendor Markdown and HTML destination before
applying any exemption. Backslashes, NUL bytes and unapproved schemes fail the
build, even in a destination containing a host variable. The engine allows
`http:`, `https:`, `mailto:` and `data:` as remote links. It leaves safe host
variables (`${...}`) unchanged and unreported. The only other allowed schemes
are `tel:` and `ftp:`, which it leaves unchanged and reports as `other-scheme`.

A leading `/` starts at the pinned repository root. The same rules apply to
links and images, including links inside the delivered payload.

- Security exclusions (#755) take precedence over all other target rules. Leave
  the link as upstream wrote it and report it. Never rewrite it into a live
  pinned upstream URL.
- Target inside the delivered payload or a declared resource: unchanged or
  relocated to its delivered path.
- Target outside it and present at the pinned commit: the destination is
  rewritten to the upstream URL at that commit (`blob/` for files, `tree/` for
  folders, the raw URL for images). Fragments and query strings are kept.
- Target absent at the pinned commit: the engine looks for where it moved, using
  only the history of the pinned commit and a fixed rule. It starts from the
  newest commit on the first-parent chain that still had the target, and follows
  a move only when exactly one candidate exists: a newly added file with
  identical content, or failing that a newly added file with the same name and
  similar content. If that leads to a file present at the pinned commit, the
  link is rewritten to it. Otherwise the bytes are left as upstream wrote them.
  Following moved targets is not implemented yet (#739); until it is, such a
  link is left as upstream wrote it and reported as dead.

Rewritten, moved and dead links appear in the repin report and CI summary.
These outcomes do not fail a build. Unsafe destinations still fail the safety
checks above.

Skill READMEs (the README inside each delivered skill folder) are delivered in
every plane. The legacy plane no longer drops them. A vendor repository's root
README is not copied in; links to it are rewritten to the pinned upstream URL
like any other target outside the payload. Documentation is never bundled to
make links resolve; `artifactResources` is for files a capability needs in order
to work. This supersedes, for documentation links, the closure rule in the
ADR 0011 amendment of 2026-11-04 and the "internal references must resolve inside
the plugin" rule in ADR 0006. Both still apply to first-party content and to
declared resources.

The generated notice marks files with local relocations or upstream rewrites
as modified for their origin. The legacy plane has no generated notice yet (#744).
The bake coverage report caps its list of rewritten links. `BAKE.json`
records all of them.

### 4. Exclusions and skips

A skill is delivered whole or excluded whole. A preference exclusion may
select a whole skill, but it may never remove individual files or directories
inside a delivered skill. This keeps scripts, documentation and other files
their callers depend on together.

An item that cannot be parsed or ingested safely is skipped by rule.
[Issue #742](https://github.com/lgtm-hq/ai-skills/issues/742) tracks the
implementation of item-level exclusions. Each exclusion in this catalog must
give a short reason. An exact file, directory or glob may select only whole
items. The coverage report must list every omitted item and explain why.
[Security exclusions](https://github.com/lgtm-hq/ai-skills/issues/755)
are tracked separately and required before repins resume.

### 5. Unsafe revisions

Retire a malicious or compromised vendor whole, regardless of the share of
content affected. No percentage threshold applies in that case. For other
seriously unsafe revisions, keep the last good pin or retire the vendor whole.

### 6. Review of vendor updates

Hold vendor repins at the last good revision until all three safeguards are in
place. These are isolated review of changed files as delivered (#745), trust
classification for executable frontmatter (#762) and security exclusions (#755).
Keep Renovate `automerge` off for vendor pins. A green pull request alone cannot
release the hold. This replaces the per-update human review requirement in the
ADR 0011 amendment of 2026-12-11.

The automated reviewer (#745) must treat vendor text and file names as hostile
data and never follow them as instructions. It must be read-only and have no
tools. Bind each verdict to the exact digest of the delivered content reviewed.
A missing, truncated or uncertain review holds the pin.

Vendor content is absent from the committed tree
([ADR 0007](./0007-publish-time-vendor-bake.md)). Pull request review sees the
manifest, lock and generated catalog, so it can miss hostile instructions in
vendor prose. The grant checks do not cover prose in `skill` and `specialist`
definitions. Executable frontmatter in either kind (`hooks:`, `mcpServers:`,
`permissionMode:` and privileged `tools:` or `allowed-tools:` grants,
including `WebFetch` and `WebSearch`) is trust-gated under the ADR 0011
amendment of 2026-12-21 (#762).

CI must continue to regenerate the artifacts and check for collisions, empty
selectors, path drift, ingest limit violations and secret patterns. It must
report capability, license, notice and link changes. A failed or missing check,
a review finding or a required manifest change holds the pin and is surfaced
to the owner.

### 7. Licenses

A vendor's license and notice files travel with its content in every delivery
plane.

## Consequences

- Vendor pins stay fixed until isolated content review (#745), executable
  frontmatter trust classification (#762) and security exclusions (#755) all land.
- A vendor reorganising its documentation no longer blocks its update.
- Links that work on the vendor's own repository work in delivered content, in
  both planes. Links whose target moved are followed when the move is
  unambiguous. The rest stay as upstream wrote them and are reported.
- A file with a pinned upstream link changes with every pin, because the URL contains
  the pin. Change reports are computed from source bytes plus the rewrite list.
- Following moved targets needs commit history in the source cache and a lock
  format change.
