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

One rule for every vendor and every delivery plane. For a relative link or image
destination in vendor Markdown:

- Target inside the delivered payload or a declared resource: unchanged or
  relocated, as today.
- Target outside it and present at the pinned commit: the destination is
  rewritten to the upstream URL at that commit (`blob/` for files, `tree/` for
  folders, the raw URL for images). A leading `/` is resolved from the
  repository root. Fragments and query strings are kept.
- Target absent at the pinned commit: the engine looks for where it moved, using
  only the history of the pinned commit and a fixed rule. It starts from the
  newest commit on the first-parent chain that still had the target, and follows
  a move only when exactly one candidate exists: a newly added file with
  identical content, or failing that a newly added file with the same name and
  similar content. If that leads to a file present at the pinned commit, the
  link is rewritten to it. Otherwise the bytes are left as upstream wrote them.
  Following moved targets is not implemented yet (#739); until it is, such a
  link is left as upstream wrote it and reported as dead.
- Destinations containing host variables are left unchanged and are not checked.

None of these fails a build. Rewritten, moved and dead links are reported in the
repin report and the CI summary.

Skill READMEs (the README inside each delivered skill folder) are delivered in
every plane. The legacy plane no longer drops them. A vendor repository's root
README is not copied in; links to it are rewritten to the pinned upstream URL
like any other target outside the payload. Documentation is never bundled to
make links resolve; `artifactResources` is for files a capability needs in order
to work. This supersedes, for documentation links, the closure rule in the
ADR 0011 amendment of 2026-11-04 and the "internal references must resolve inside
the plugin" rule in ADR 0006. Both still apply to first-party content and to
declared resources.

Files with rewritten links are noted as modified in the generated notice for
their origin. The legacy plane has no generated notice yet (#744); until it has
one, its bake coverage report lists rewritten links, capped, and `BAKE.json`
records all of them.

### 4. Exclusions and skips

An item that cannot be parsed or ingested safely is skipped by rule. A vendor
entry may exclude paths. Each exclusion names an exact file, a directory or a
glob, and carries a short reason. Exclusions are a plain list with no other rule
language. The coverage report lists every item found under a declared root that
is not delivered, and why. Nothing is left out silently.

### 5. Unsafe revisions

If a revision contains malicious or seriously unsafe content, the pin does not
move. The vendor then stays at the last good pin or is retired whole. Parts of a
vendor are never stripped.

### 6. Review of vendor updates

No person reviews each vendor pin update. This supersedes the human-review
requirement in the ADR 0011 amendment of 2026-12-11.

A pin update is checked by CI: the deterministic repin checks (regeneration
succeeds; collisions, selectors that match nothing and path drift fail; added
and removed capabilities, license and notice files and link changes are
reported; ingest limits and secret-shape checks apply) and the AI review of the
pull request. An update that fails a check, needs a manifest change, or is
flagged by the review is an exception. Exceptions are surfaced to the owner and
the pin does not move until they are resolved.

Known limit. Vendor content is not committed
([ADR 0007](./0007-publish-time-vendor-bake.md)), so these checks read the
manifest, the lock and the generated catalog. No person and no model reads the
vendor's prose or scripts until an automated content review of the delivered
files exists. That review is backlog work
([#745](https://github.com/lgtm-hq/ai-skills/issues/745)) and is not part of
this decision. Meanwhile, three things protect consumers
from a hostile revision: executable surfaces are denied by default and grants
bind the delivered digest (ADR 0011); merging does not publish; a pin can be
held or a vendor retired under section 5.

Vendor pin updates keep Renovate `automerge` off until the content review
exists. Whoever operates the repository, a person or the orchestrating agent,
merges a green update as routine work, without a per-update human review.

### 7. Licenses

A vendor's license and notice files travel with its content in every delivery
plane.

## Consequences

- Vendor updates no longer wait for a person to review them.
- A vendor reorganising its documentation no longer blocks its update.
- Links that work on the vendor's own repository work in delivered content, in
  both planes. Links whose target moved are followed when the move is
  unambiguous. The rest stay as upstream wrote them and are reported.
- A file with a rewritten link changes with every pin, because the URL contains
  the pin. Change reports are computed from source bytes plus the rewrite list.
- Following moved targets needs commit history in the source cache and a lock
  format change.
