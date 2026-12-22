# Provenance and lineage

The engine records declared origin chains for capabilities and resources. Hop zero
is the origin; the last hop is the current publisher. Local, uncommitted payloads
use a null revision. Imported publications use the consumer's exact SHA pin.
Publisher short names never authorize origin denies: denies match origin locators
at every depth, including required resource chains. Renames, frontmatter rewrites,
explicit migrations and resource copies retain earlier hops. A denied shared
resource invalidates every kept capability that requires it.

`policy.deny.origins` entries match recorded origin locators exactly and
case-sensitively (for example `github.com/owner/repo`). A trailing `*` is a raw
string prefix: `github.com/owner/*` matches every repository of that owner, and
`github.com/own*` also matches `github.com/owner-two/x`. Deny entries are not
normalized, so `owner/repo`, an `https://` URL, a `.git` suffix or different
letter case never matches a recorded `github.com/owner/repo` hop. Imported hops
use the consumer's pinned vendor repository. When a consumer omits
`publisher.repo`, its own local hops use the publisher ID as a descriptive
origin, never as imported trust evidence. The engine records only the `alias`
transform it observes; `frontmatter-name` and other transforms come from an
authenticated index, and an undeclared rewrite is never inferred.

Provenance is an authenticated declaration, not a detector of copying. An imported
`ai-skills.lineage.json` index is an array of records governed by
[`schema/lineage.v1.schema.json`](../schema/lineage.v1.schema.json). The engine checks
its last origin and revision against the import pin and binds its last path and
tree digest to observed bytes. A committed index can use `rev: null` on its final
hop because it cannot embed its own commit SHA. The importing pin supplies that
revision. Ancestors must still carry explicit revisions, and a conflicting final
revision fails verification. Caller-supplied offline snapshots still receive a
pin-unverified warning: a claimed revision does not authenticate those bytes.
The schema ships in the engine wheel; ingestion never relies on the caller's
working directory. `plan --json` embeds each record's ordered chains and claims;
text plans print all hops. Multiple chains retain the union of known ancestry.
Denies run before any subsequent content deduplication.

When you run `repin`, the report includes path moves for declared skills outside
your selected set. For re-exports, the engine can advance an ancestor in
`ai-skills.lineage.json` when the pinned payload still has the same digest and
its identity is unchanged or explicitly migrated. Changed bytes require a new
declaration. Review the index alongside the manifest and lock. To repeat a
comparison after a repin, use `--keep-sha --baseline-ref <commit>`. The baseline
uses the manifest, lock and optional lineage index from that commit.

Managed installs use the published skill name or collision alias as the directory
name. It must be one safe path segment. Names such as `team_helper` and `TeamHelper`
retain their spelling. Builds and installs reject names that match after NFC
normalization and case folding. This includes `Start` and `start`, as well as
composed and decomposed spellings of `café`. If an older artifact omits `names`,
the installer uses the last segment of the skill ID. Empty or ambiguous names fail.
Receipts keep the resolved name across ID migrations. When an update changes
only the case or Unicode normalization of a managed skill directory, the
installer renames it through a temporary sibling. Rollback restores the original
spelling. This also applies when upgrading an older ID-based installation.
The installer reserves the prefix `.ai-skills-rename-` in any letter case for
temporary directories. If a rename is interrupted, run `sk rollback` before
retrying. Leave the managed and temporary directories in place.

On HFS+, the filesystem stores composed names in decomposed form. After a
successful rename from NFD to NFC, rollback can refuse the directory because
its stored spelling differs from the receipt.

Manifest vendors resolve their own imports recursively at their declared pins.
Only explicit package exports carry nested imports to a consumer. For offline
planning, supply direct snapshots with `--vendor-root y=PATH` and nested snapshots
with `--vendor-root y/x=PATH`. Missing recursive inputs remain visible and fail
strict provenance. Re-export cycles and excessive nesting fail closed. Acquisition
requires the existing explicit inventory fetch option; planning never fetches or
executes vendor code. Vendor policy and trust overrides never loosen the final
consumer's policy. Publisher-local migrations and authorship claims are descriptive
metadata, subject to the consumer's vetoes.

For each shipped payload file, the engine compares SHA-256 with every file in that
publisher's own declared pinned input trees, including files outside import
filters. Byte equality without the corresponding origin and revision raises
`provenance.missing-lineage`. This proves byte equality, not authorship, and does
not invent ancestry. `policy.provenance.mode: warn` reports warnings; `strict`
reports errors, including `provenance.unverifiable-lineage` for unbound indexes.
This catalog declares strict mode.

Full-pin comparison reads every regular file, including unselected documentation.
An unrelated relative file alias is validated without following or deleting it:
it must point directly to an existing regular file inside the same pin, with no
symlink path segments. Its canonical target is still compared. Directory, dangling,
chained and escaping aliases fail comparison. Capability and resource collection,
reference validation and artifact copying continue to reject all payload symlinks.

An independently authored claim uses
`overrides.attestations: [{capability, path, independentlyAuthored: true, reason}]`.
The path names a file relative to that capability's payload. Claims travel with
published chains. Only the final consumer's
`policy.provenance.acceptAttestations: true` can clear missing-lineage failures.
Claims against known imported ancestry or consumer origin denies are rejected as
`provenance.attestation-conflicts-lineage`; they never erase recorded ancestry.

Nothing beyond the publisher's declared inputs is checked. Concealed or hand-copied
content from undeclared inputs is not detected. An independent publisher that does
not import X gains no X ancestry or diagnostic merely by shipping identical bytes.
A transformation that changes every file also evades the byte-equality tripwire
when the publisher conceals that ancestry.
The lineage declaration also cannot establish license ownership or originality;
license and notice obligations still apply through imports and re-exports.

## Amendment: owner decision A (2026-11-04)

[The owner decision](https://github.com/lgtm-hq/ai-skills/issues/573#issuecomment-6627648836)
clarifies the publisher scope above: an authenticated, verified re-export uses
its actual source publisher's declared inputs, checked recursively at that
source. The catalog's other pins are siblings, and byte equality supplies no
ancestry between them. Local and unbound catalog copies retain the strict
comparison against **all** declared catalog inputs, regardless of file size or
import filters. Authentication failures, origin denies and conflicting
independent-authorship claims still fail.

The versioned `artifactResources` declaration on packages and mapped packages
lists resources and binds each local `role/name` to its complete transitive
resource ID list. Version 1 requires `version: 1`, `resources: [{id, path}]` and
`bindings: {role/name: [resource-id, ...]}`. Directories include all their files.
Structural references from every projected resource must resolve within the
capability or its declared resources; incomplete closure fails publication.
Under [ADR 0012](adr/0012-vendor-content-policy.md) section 3, this closure
covers functional resources only, the files a capability needs in order to work.
A vendor documentation link outside the payload is rewritten to the pinned
upstream URL instead of being declared.
These resources pass the same ingestion, lineage, consumer veto and shipped
origin notice checks as ordinary resources. They are copied into the artifact's
capability-local `_shared/` tree and structurally understood references relocate.

The legacy compatibility writer deliberately ignores this field. Unchanged
legacy registries and `plugins-baked/` **do not deliver these dependencies**.
Ordinary resource/dependency declarations retain their existing rejection when
legacy cannot represent them. See the dated amendment in
[ADR 0011](adr/0011-manifest-provenance-locks-artifacts-trust.md).
