<!-- markdownlint-disable MD024 MD013 -->

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

### Changed

### Deprecated

### Removed

### Fixed

### Security

## [0.37.0] - 2026-12-31

### Added

- **adapters**: deliver trusted hooks and MCP servers by config key (#773) (3565eb0)
- **adapters**: deliver verified Codex plugins from filtered artifacts (#770) (3d2d001)
- **parity**: validate host evidence and enforce strict delivery (#769) (af554c2)
- **gateway**: migrate legacy installs and registries to engine v2 (#768) (6650452)
- **vendors**: exclude unsafe items and their transitive dependents (#766) (4cac34d)
- **vendors**: deliver caveman's cavecrew agents as specialists (#756) (cf69720)
- **trust**: gate executable skill and agent frontmatter under ADR 0011 (#764) (42204e8)
- **manifest**: exclude vendor paths by file, directory or glob with a reason (#754)
  (bd2215a)

### Changed

- **lintro-add**: point plugin authors to current tool packages (#810) (cc37a77)
- **skills**: describe one short shape for pull request descriptions (#802) (0fad59d)
- bring the workflows in line with lgtm-ci 0.135.1 (#812) (49795dc)
- let the collecting jobs read the run's artifacts (#811) (a0f536d)
- **deps**: catch up on Renovate updates (#804) (1d8a879)
- **deps**: catch up on Renovate updates (#803) (8341259)
- **renovate**: use the shared dependency groups (#800) (a6842a4)
- **deps**: catch up on all Renovate updates (#799) (e74044e)
- **deps**: lock file maintenance (#797) (c3a3679)
- **deps**: update lgtm-ci to v0.130.1 and lintro to 0.194.0 (#796) (f409be7)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.129.0 (minor) (#753) (b076681)
- **deps**: override css-select to 7 to clear domutils advisories (#793) (c625de4)
- **e2e**: verify two-hop vendor denial and safe repins offline (#771) (5a9a5fe)
- **release**: trim bundled Python and enforce native payload budgets (#767) (f020296)

### Fixed

- **lintro-review**: preserve local edits during API reviews (#809) (cfdcf05)

## [0.36.0] - 2026-12-21

### Added

- **engine**: rewrite outside-payload vendor links to pinned upstream URLs and report
  them (#752) (0e5fb67)

### Changed

- **adr**: add ADR 0012 vendor content policy (#751) (46766fa)
- document installation by release and set documentation standards (#714) (7e33296)
- **deps**: catch up on all Renovate updates (#750) (0001d33)
- **deps**: catch up on all Renovate updates (#747) (9e8febd)
- **deps**: run site jobs on Node 26 and keep TypeScript 6 for astro check (#724)
  (beb7362)

### Fixed

- **engine**: reject unsafe vendor links and resolve paths from the pinned root (#763)
  (58d2e01)

## [0.35.1] - 2026-12-17

### Changed

- **deps**: catch up on all Renovate updates (#727) (b986f83)
- **deps**: update lintro (#683) (1e15914)

### Fixed

- **release**: skip identical npm packages and verify the published set (#734) (4cdd1e2)

## [0.35.0] - 2026-12-16

### Added

- **site**: deploy Astro and TurboThemes docs site to GitHub Pages (#715) (4b35283)

### Fixed

- **install**: detect a real console on Windows before prompting (#719) (93bec3a)

## [0.34.1] - 2026-12-16

### Fixed

- **distribution**: keep Windows drive paths out of tar arguments (#716) (18e97a9)

## [0.34.0] - 2026-12-16

### Added

- **trust**: bind executable grants to origin, digest and execution surface (#708)
  (4563e81)
- **adapters**: project instruction, specialist and workflow roles (#704) (10feb5d)
- **release**: attest capability artifacts and verify provenance offline (#705)
  (26dd272)
- **policy**: enforce organization restrictions before install planning (#703) (90200d2)
- **install**: add delivery modes and explicit scope with role-agnostic file modes
  (#699) (7286bf3)
- **cli**: add help and version flags and clarify bundle installs (#698) (1e53d2e)

### Changed

- **distribution**: deliver pinned artifacts through a bundled Python engine (#706)
  (4aa7c4d)
- **backlog**: honor repository release cadence and active owner holds (#696) (05cd679)
- **skills**: apply reviewed review, lint and Python rules (#695) (6706efd)
- **gateway**: replace the vendored Renovate harness with a query test (#689) (3add874)
- **deps**: catch up on all Renovate updates (#687) (e3f18e0)
- **deps**: catch up on all Renovate updates (#685) (7aef5a1)
- **deps**: catch up on all Renovate updates (#682) (0010606)

### Fixed

- **gateway**: honor or refuse native scope per host evidence (#707) (daaf109)
- **ci**: isolate workflow runs and cancel superseded PR checks (#702) (ab8bc65)
- **engine**: resolve vendor file symlinks consistently in lock and repin (#701)
  (7d2b967)

## [0.33.0] - 2026-12-09

### Changed

- **vendors**: re-source anthropics claude-code skills from claude-plugins-official
  (#679) (769bde9)

### Fixed

- **ci**: accept the Conventional Commits breaking marker in commitlint (#681) (db1adf0)

## [0.32.0] - 2026-12-09

### Added

- **ci**: add artifact-only retention policy (#676) (e4e8fa6)
- **install**: install receipts, durable transaction journal, crash recovery and
  rollback (#658) (041cbea)
- **install**: add the destination adapter contract and registry (#657) (40cf427)
- **install**: consume artifacts with digest verification, filtering, origin denies and
  a consumer profile (#655) (4478858)

### Changed

- **deps**: catch up on all Renovate updates (#678) (57afbe8)
- **deps**: update step-security/harden-runner action to v2.22.4 (patch) (#673)
  (fe54666)
- **deps**: consolidated dependency catch-up (open and rate-limited Renovate updates)
  (#667) (8b33d09)

### Fixed

- **ci**: accept suffixless cleanup origins (#677) (f3196fe)

## [0.31.0] - 2026-11-05

### Added

- **vendors**: add init, validate and add authoring commands (#576) (#651) (bc4ea54)
- **vendors**: rebuild repin on the lock/artifact model (#577) (#650) (8971c07)
- **envelopes**: generate host plugin manifests from the artifact (#575) (#649)
  (62c74a8)
- **engine**: add ai-skills.lock, frozen source cache and lock/build commands (#574)
  (#648) (d9dc931)
- **engine**: build deterministic capability artifacts (#573) (#646) (da01337)
- **provenance**: preserve authenticated capability lineage (#571) (#642) (bd9c4dd)
- **selection**: add dependency-aware capability planning (#570) (#640) (e0187e0)
- **engine**: add deterministic capability inventory (#569) (#638) (bb9f354)
- **manifest**: introduce versioned ai-skills manifest (#568) (#635) (0891fba)

### Changed

- **changelog**: drop duplicate #570 Unreleased entry (#653) (660c02d)
- **core**: batch M6 review follow-ups (#634) (#652) (3371796)
- **engine**: package version normalization follows SemVer 2.0.0 strictly and
  rejects numeric prerelease identifiers with leading zeroes and non-ASCII
  digits, which the former regex accepted; first shipped in 0.30.9 (#633, #634).

### Fixed

- **ci**: adopt released aggregate gate repair (#645) (#647) (a2dfdee)
- **security**: harden untrusted vendor ingestion (#572) (#643) (8615480)
- **release**: prevent automatic mid-milestone merges (#636) (#637) (2da6c99)

## [0.30.9] - 2026-11-02

### Changed

- **engine**: extract typed Python engine package (#567) (#633) (fe78e4f)
- **gateway**: migrate gateway to strict TypeScript (#566) (#632) (8a05c74)

### Fixed

- **docs**: retain durable install-plane evidence citations (#629) (#630) (fb3468e)

## [0.30.8] - 2026-11-02

### Changed

- **adr**: define engine contracts and glossary (#565) (#624) (4fbc6d2)
- **adr**: amend selection, delivery and collision decisions (#564) (#616) (375f213)
- **adr**: define provisional engine runtime planes (#613) (032ee30)
- **lint**: run every lintro tool by default (#623) (#625) (13343b8)
- **deps**: drop unused pip-audit dev dependency (#621) (063a4b2)
- **deps**: lock file maintenance (#550) (c03f5bf)
- **research**: measure install-plane distribution for #562 (#615) (41e6bac)
- **research**: record host load-path evidence (#563) (#617) (14ea565)

### Fixed

- **research**: complete M5 deferred review findings (#614) (#627) (079d3d1)

## [0.30.7] - 2026-11-01

### Changed

- **deps**: update anthropics/skills pin from `41bbe19` to `ca45fc4` (#606) (4e14c33)
- **deps**: update davidondrej/skills pin from `8eadd74` to `7201ee3` (#609) (9e8acb5)

### Fixed

- **vendors**: harden final M4 publication diagnostics (#607) with bounded sticky
  comments, clear JSON nesting errors, and validation before atomic artifact
  publication (#608) (a5100c3)

## [0.30.6] - 2026-11-01

### Changed

- **deps**: update lintro (#600) (4425495)
- **deps**: update lintro (#597) (dfc9d63)
- **deps**: update lintro (#560) (718466e)
- **deps**: update lintro (#559) (7e9c91f)
- restore block egress policy and pin lgtm-ci v0.79.2 (#558) (c9a4015)
- adopt lgtm-ci v0.79.0 and map CODEX_AUTH_JSON for subscription reviews (#556)
  (0b21c94)
- **deps**: update dependency node to 26.12.1 (major) (#555) (be86d8a)
- **deps**: update lgtm-hq/lgtm-ci to v0.78.1 (#553) (7a5dfe7)

### Fixed

- **security**: verify shared uv and bun installer pins (#603) (8ec7cf6)
- **vendors**: open signed vendor pin PRs that run CI (#522) (#598) (bf09c63)

## [0.30.5] - 2026-10-27

### Fixed

- **ci**: temporarily switch harden-runner egress to audit (#551) (6731edf)

## [0.30.4] - 2026-10-22

### Changed

- **deps**: update astral-sh/setup-uv action to v10.3.1 (patch) (#544) (9e39cb7)
- **deps**: update dependency ubuntu to 26.04 (major) (#528) (bda13be)
- pin the all-checks gate to lgtm-ci v0.78.0 (#542) (5ff1141)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.78.0 (minor) (#541) (ab672ef)
- add all-checks gate so auto-merge waits for every check (#539) (1156ed1)
- **actionlint**: allow ubuntu-26.04 runner labels (#538) (4de60b3)
- **deps**: update step-security/harden-runner action to v2.22.2 (patch) (#537)
  (a84626e)
- **deps**: update lintro (#536) (29b9aa0)
- **deps**: lock file maintenance (#535) (abb62df)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.77.7 (#533) (d4115c8)
- **deps**: update dependency python to 3.15.0 (minor) (#532) (eb29b5c)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.77.5 (minor) (#529) (f394162)
- **deps**: update github-actions (#513) (94c9c40)
- **deps**: lock file maintenance (#531) (77f4bf7)
- **deps**: lock file maintenance (#530) (64070ed)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.75.2 (patch) (#527) (5981947)
- **deps**: update lintro (#526) (a8589de)
- **deps**: update lintro (#525) (b59ea7b)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.75.1 (patch) (#524) (7ee2a52)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.75.0 (minor) (#518) (45e1ae4)
- **lintro**: adopt org lintro config baseline (#520) (bc08ca0)
- **deps**: lock file maintenance (#519) (9227c1b)
- **deps**: update lintro (#516) (4378f34)
- **deps**: update lintro (#515) (bd56fe5)
- **deps**: update lintro (#514) (22e0d6b)
- **deps**: update lintro (#510) (0082301)
- **deps**: lock file maintenance (#509) (31fc6c7)
- **deps**: update lintro (#508) (7382f02)
- **deps**: update lintro (#507) (cbf98ce)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.74.6 (patch) (#506) (4ea6357)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.74.5 (patch) (#505) (964cfed)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.74.4 (minor) (#479) (9b31955)
- **deps**: update lintro (#503) (2cff257)

### Fixed

- **tests**: derive gateway expectations from current catalogs (#547) (c25104d)

## [0.30.3] - 2026-09-17

### Changed

- **deps**: update astral-sh/setup-uv action to v10.1.0 (minor) (#474) (458bb72)
- **deps**: update lintro (#500) (84e795b)
- **deps**: update lintro (#499) (6bbae13)
- **deps**: update lintro (#498) (5f4b4fc)
- **deps**: update lintro (#497) (8a3b83a)
- **deps**: lock file maintenance (#493) (960bb47)
- **deps**: update lintro (#492) (9dc0428)
- **deps**: update lintro (#491) (f9a803e)
- **deps**: update lintro (#490) (14362d8)
- **deps**: update lintro (#489) (eb28089)
- **deps**: update lintro (#488) (27bf750)
- **deps**: update lintro (#487) (62af4a1)
- **deps**: update lintro (#486) (fb05e8a)
- **deps**: update lintro (#485) (592775c)
- **deps**: update lintro (#484) (70bdffe)
- **deps**: update lintro (#483) (194c65a)
- **deps**: update lintro (#482) (ff48b02)
- **deps**: update lintro (#481) (cdf53bc)
- **deps**: update lintro (#480) (aa7aabe)
- **deps**: update lintro (#478) (b709e7d)
- **deps**: update lintro (#477) (c1a4471)
- **deps**: update lintro (#475) (cf79d15)
- **deps**: update lintro (#473) (b2df005)
- **deps**: update lintro (#472) (2a35ab3)
- **deps**: update lintro (#471) (5330788)
- **deps**: update ghcr.io/lgtm-hq/py-lintro:latest docker digest to 60e4c72 (#470)
  (f88d3bb)
- **deps**: update lintro (#469) (ab98120)
- **deps**: update lintro (#468) (2612787)
- **deps**: update lintro (#467) (4a48c27)
- **deps**: update lintro (#466) (89bfbbf)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.69.8 (#465) (6d9bfcd)
- **vendors**: re-pin davidondrej (#464) (dccdbd9)
- **vendors**: re-pin mattpocock (#463) (0a719e2)
- **vendors**: re-pin caveman (#462) (fdb3a06)
- **vendors**: re-pin anthropics-claude-code (#461) (367ce21)
- **vendors**: re-pin anthropics (#460) (d82d37d)

### Fixed

- **deps**: update dependency @clack/prompts to 1.8.1 (minor) (#476) (9c5b12f)

## [0.30.2] - 2026-09-07

### Changed

- **deps**: update dependency lgtm-hq/lgtm-ci to v0.69.7 (patch) (#455) (df1c598)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.69.6 (patch) (#446) (c7666ae)
- **deps**: update lintro (#454) (da7070b)
- **deps**: update lintro (#449) (78850fc)
- **deps**: update ghcr.io/lgtm-hq/py-lintro:latest docker digest to dcf9e90 (#448)
  (399ca4c)
- **deps**: lock file maintenance (#447) (a7f7571)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.69.4 (patch) (#437) (f132a29)

### Fixed

- **vendors**: tolerate upstream content drift in vendor re-pin (#453) (e188f39)

## [0.30.1] - 2026-09-06

### Fixed

- **ci**: exclude private plugin-engine-lab links from external link check (#442)
  (1c6ddf3)

## [0.30.0] - 2026-09-06

### Added

- **lintro-review**: add lintro-review skill as standard third pre-push pass (#440)
  (ae030f6)

### Changed

- **deps**: update lintro (#443) (c334614)
- **deps**: update lintro (#441) (4060eb8)
- **deps**: update lintro (#439) (bec0a8e)

## [0.29.1] - 2026-09-05

### Changed

- **lintro**: align version comments (#431) (43955c6)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.69.2 (minor) (#353) (bb550c0)
- **deps**: update lintro (#435) (e3bfc5b)
- **deps**: update lintro (#434) (45c4155)
- **deps**: update dependency python to 3.14.7 (minor) (#428) (93c0200)
- **deps**: update lintro (#433) (8bed2fb)
- **deps**: update lintro (#432) (91be8b4)
- **deps**: update lintro (#427) (131a054)

### Fixed

- **babysit-pr**: verify CodeRabbit reviewed the current head before merge (#436)
  (6c115b5)

## [0.29.0] - 2026-08-31

### Added

- **vendors**: re-pin and update flow for vendor plugins (#426) (2cb175a)
- **vendors**: define and bake the five registered vendors (#424) (ee88c02)
- **vendors**: define and bake the five registered vendors as plugins —
  mattpocock, anthropics (`document-skills`, `example-skills`,
  `claude-api`), anthropics-claude-code, caveman, and davidondrej —
  with collision renames (`teach-davidondrej`, `handoff-davidondrej`,
  `frontend-design-claude-code`). Gateway catalog merges baked plugins
  for `--skill` / `--vendor` install; versions are pin-derived. Lock
  keys are baked plugin ids (`document-skills`), not vendor ids
  (`anthropics`). Existing locks keyed by vendor id still update when
  `pluginId === vendor`; `sk doctor --repair` cannot rematerialize
  those legacy entries — wipe and reinstall.
- **vendors**: re-pin command and weekly per-vendor PRs that bump a pin,
  re-bake, and summarize skill/coverage/collision deltas without
  committing bake output. Collision failures stay reviewable; PRs never
  auto-merge. Existing re-pin PRs summarize against main's full
  `vendors.yaml` (`--baseline-ref`), not a SHA-only reset of the PR
  branch. Existing branches also push a merge from main when catalogs
  are unchanged, so the remote PR does not stay behind while the body
  updates. Collision summaries still refresh an existing PR when
  catalogs are already current; only a hard CLI failure with an empty
  summary aborts before `gh pr edit`. Re-pin jobs disable persisted
  checkout credentials and authenticate `git fetch` / `git push` from
  `GH_TOKEN` via `gh auth setup-git`.
- **docs**: ADR-0007 — vendor bake output is a publish-time artifact, not
  repo content.

### Changed

- **lintro**: teach build-time artifact generation in add/verify skills (#417) (fb28355)
- **vendors**: bake vendor plugins at publish time (#423) (19c2808)
- **deps**: update lintro (#422) (555b739)
- **deps**: lock file maintenance (#420) (1d33372)
- **deps**: update step-security/harden-runner action to v2.21.1 (patch) (#419)
  (8c47f39)
- **deps**: update lintro (#418) (5fa7f71)
- **deps**: update lintro (#416) (9733d19)
- **release**: version 0.28.0 (#414) (48f07e9)
- **vendors**: bake `plugins-baked/` at CI and npm publish time instead of
  committing the tree. `--check` validates a local bake when present and
  succeeds when the gitignored tree is absent. The package sync copies
  bake output into the tarball only after a bake; first-party catalog
  checks are unchanged.

### Removed

- **vendors**: committed `plugins-baked/` placeholders (empty marketplace,
  coverage, `BAKE.json`) from the #378 bake pipeline.

## [0.28.0] - 2026-08-28

### Added

- **vendors**: add bake pipeline for vendor plugin slices (#411) (518d249)
- **vendors**: bake pipeline for registry plugin slices — `plugins-baked/`
  marketplace-shaped output with symlink/path-escape rejection, coverage
  report, global explode-name collision guard, pin-derived versions, and
  inode-preserving publish with backup restore so `plugins-baked/` stays
  present for resident shells (ADR-0005, ADR-0006).

### Changed

- **deps**: update lintro (#412) (318f07d)
- **deps**: update lintro (#410) (20f7274)

## [0.27.0] - 2026-08-28

### Added

- **vendors**: add registry schema for vendor plugin definitions (#408) (35fe46c)
- **vendors**: registry schema for vendor plugin definitions — optional
  `plugins[]` with `skillsRoot`, `skills` (`"*"` or paths), `extraSkills`,
  `renameSkills`, and `agents` (kebab-case agent `.md` component names).
  Python tooling fail-closed validates slices; collision renames are
  reviewed registry edits (ADR-0005). The five vendors stay index-only
  until the bake-the-vendors issue fills them.

### Changed

- **vendors**: `skillRoots` entries must be canonical relative POSIX
  paths (no trailing slash, whitespace, backslashes, or `.` / `..`
  components), matching plugin `skillsRoot` rules. Globs remain allowed.

## [0.26.0] - 2026-08-28

### Added

- **gateway**: add sk doctor with cached probe, repair, and migrate (#405) (00ba8ee)
- **gateway**: `sk doctor` — cached per-host capability probe, lock↔disk
  report, `--repair` for missing installs, and explicit `--migrate <host>`
  for projector cutover. Install consults `~/.ai-skills/doctor.json` instead
  of probing on every run. Ambiguous hosts ask once and persist; `-y` fails
  closed. Manual host ritual: `docs/smoke-test.md`.

### Changed

- **deps**: update lintro (#404) (bd07c4f)

## [0.25.0] - 2026-08-28

### Added

- **gateway**: transactional explode fallback with collision handling (#402) (84f4415)
- **gateway**: transactional explode fallback — stage, collision-check, then
  commit. Byte-identical dests are skipped and not owned; different content
  hard-errors before any dest write. Remove unlinks dest skill symlinks
  without following into the managed store, hash-verifies copied trees,
  leaves modified files, and prunes nested empty directory trees. Dangling
  dest skill symlinks are treated as empty (replaceable on explode, unlinked
  on remove) so they cannot poison later installs. An unowned leftover store
  is replaced when dest is absent and no other dest or lock plugin still
  consumes it, so remove-then-reinstall cannot collide. A live consumer of
  that store is a hard error, including owned updates that would rewrite a
  shared store. Update preserves `--copy` dest directories
  instead of rewriting them as store symlinks, including the skills-CLI
  fallback path. Vendor installs
  and first-party installs without a catalog checkout still use the skills
  CLI (no collision doctrine until bake). That CLI lock records the full dest
  tree so later remove can hash-verify nested files, not only `SKILL.md`.
  Install repair preserves existing `--copy` dest directories the same way
  update does. Identical dest skips emit a warning (ADR-0005 class 1). A
  regular file at a dest skill path is a collision, not a `SKILL.md` match.
  Update snapshots catalog-retired dests, then unlinks them before writing
  the new lock. A cleanup failure leaves the previous lock owning those
  paths; a later lock-write failure restores the snapshots. Stale cleanup
  does not unlink a dest another plugin in the same update still catalogs.
  Empty explode
  claims retain prior owned files still in the current catalog. A CLI-fallback
  update hashes the full dest skill tree so nested files are locked and later
  remove can delete them.

## [0.24.0] - 2026-08-28

### Added

- **gateway**: native projectors for Cursor, Claude, and Copilot (#400) (c6e9ee2)
- **gateway**: native projectors for Cursor (local plugin tree), Claude Code,
  and GitHub Copilot (host CLI). `--projector native|explode` overrides the
  per-host default until `sk doctor` lands. Vendor installs stay exploded.

## [0.23.0] - 2026-08-28

### Added

- **gateway**: plugin-only selection UX for install/list/update/remove (#398) (05959c9)

### Changed

- **gateway**: plugin-only selection for install/list/update/remove. `--skill`
  names a plugin, not a skill; vendor cherry-picks are rejected. `update`
  no-ops when the pin and files match; `remove` hash-verifies deletes and
  leaves modified files with a warning. A failed plugin install rolls back
  newly written skill directories. Wipe and reinstall (`sk remove` then
  `sk install --bundle` / `--skill` / `--vendor`) if an older per-skill
  cart left a mixed lock.

## [0.22.1] - 2026-08-28

### Fixed

- **gateway**: default lockEnvironment so production install writes a lock (#396)
  (a5f0197)

## [0.22.0] - 2026-08-28

### Added

- **gateway**: lock schema v2 with disk reconciliation (#394) (ca4ea90)
- **docs**: six ADRs recording the plugin-canonical architecture (#370).

### Changed

- **readme**: rewrite for plugin marketplace installs (#393) (d3a3e2b)
- **adr**: record plugin-canonical architecture decisions (#391) (3be710d)
- **docs**: rewrite README for plugin marketplace installs, generated plugin
  table, and harness-agnostic framing (#371). Former `bunx skills add --all`
  / Clack wizard users should switch to host `plugin marketplace add` plus
  `plugin install <id>@ai-skills`, or gateway `sk install --bundle`.
- **manifests**: stamp Claude marketplace `name` / `owner` so host install
  commands resolve `@ai-skills` (#371).
- **gateway**: lock schema v2 records plugin-level entries with per-agent
  file hashes and reconciles them against disk (#372). Existing v1
  `ai-skills-lock.json` / `~/.ai-skills/lock.json` files are treated as
  empty — wipe and reinstall (`sk install`) to rebuild. `skill list`
  annotates MISSING and MODIFIED installs instead of listing them as
  healthy. Closes #367.

## [0.21.0] - 2026-08-27

### Added

- **manifests**: generate Cursor marketplace adapter (#390) (1a716da)

### Changed

- **manifests**: generated Cursor marketplace adapter at
  `.cursor-plugin/marketplace.json`, plus `$generated` do-not-edit markers
  on both host adapters (#369).

## [0.20.0] - 2026-08-27

### Added

- **bundles**: add kebab-case plugin ids and sliced marketplace (#388) (b719476)

### Changed

- add Cloud Agent development environment config (#387) (83613f8)
- **bundles**: kebab-case plugin ids, `pre-push` → `review`, `agents` →
  `subagents`, and metadata-sliced marketplace entries (#368). Gateway
  `--bundle pre-push` / `--bundle agents` become `--bundle review` /
  `--bundle subagents`.

## [0.19.0] - 2026-08-26

### Added

- add org AI review via lgtm-ci reusable (#365) (5ff0c14)

### Changed

- **deps**: update lintro (#364) (1569e07)
- **deps**: lock file maintenance (#363) (57edfe2)
- **deps**: update lintro (#362) (147930c)
- **deps**: update lintro (#361) (7e34465)
- **deps**: update lintro (#360) (7174af5)
- **deps**: update lintro (#359) (864095e)
- **deps**: update lintro (#358) (99fb559)
- **deps**: update lintro (#357) (5e9721b)
- **deps**: update lintro (#356) (5ded36a)
- **deps**: update lintro (#355) (8c4f827)
- **deps**: lock file maintenance (#354) (4a1f6f6)
- **deps**: update lintro (#352) (105c4e0)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.63.1 (patch) (#349) (9c32471)
- **deps**: update astral-sh/setup-uv action to v10.0.1 (major) (#342) (a651a97)
- **deps**: update github-actions (#334) (a90fbd5)
- **deps**: update lintro (#351) (74c318b)
- **deps**: update lintro (#350) (bb0c253)
- **deps**: update lintro (#348) (eb1c24e)
- **deps**: update lintro (#347) (59c33ed)
- **deps**: update lintro (#345) (347d1eb)
- **deps**: update lintro (#344) (7430a19)
- **deps**: update lintro (#343) (5891a7a)
- **deps**: update lintro (#341) (374601b)
- **deps**: update lintro (#340) (048e416)
- **deps**: update lintro (#339) (3f64cbc)
- **deps**: update lintro (#338) (72a7b98)
- **deps**: lock file maintenance (#337) (a970d1f)
- **deps**: update lintro (#336) (62c6a43)
- **deps**: update lintro (#335) (f338412)
- **deps**: update lintro (#333) (eb859ee)
- **deps**: update lintro (#332) (dbc09bd)
- **deps**: update lintro (#331) (35d3752)
- **deps**: update lintro (#329) (a49c4f8)
- **deps**: update step-security/harden-runner action to v2.20.1 (patch) (#330)
  (b3c848c)
- **deps**: update lintro (#328) (293e56f)
- **deps**: update lintro (#327) (d421fc2)
- **deps**: update lintro (#326) (61de697)

## [0.18.0] - 2026-08-04

### Added

- **npm**: surface installed skills and update signals in install wizard (#324)
  (d46b856)

### Changed

- **deps**: update lintro (#322) (17ba8f0)

## [0.17.0] - 2026-08-04

### Added

- **skills**: add sweep-prs skill (#318) (1dcc949)

## [0.16.1] - 2026-08-04

### Fixed

- **babysit-pr**: forbid --subject/--body on gh pr merge (#317) (501f806)

## [0.16.0] - 2026-08-04

### Added

- **vendors**: add davidondrej/skills as SHA-pinned gateway vendor (#313, #316) (05c975e)

### Changed

- **scripts**: document TypeError in changed Raises contracts (#314) (0c8764d)

## [0.15.0] - 2026-08-04

### Added

- **skills**: add audit-merges skill (#309) (8c1d071)

### Changed

- **babysit-pr**: make CodeRabbit rate limit non-blocking on exit (#275) (8db4ac4)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.63.0 (minor) (#295) (a76c90a)
- **deps**: update lintro (#307) (22dfb69)
- **deps**: lock file maintenance (#310) (57e61e3)
- **deps**: update lintro (#306) (1791ac3)
- **deps**: lock file maintenance (#305) (d8fc164)
- **deps**: update lintro (#304) (b11c059)
- **deps**: update lintro (#303) (455d30d)
- **deps**: update lintro (#302) (570d9ca)
- **deps**: update lintro (#301) (b249016)
- **deps**: update lintro (#300) (60325f6)
- **deps**: update lintro (#299) (57c157a)
- **deps**: update lintro (#298) (454be5f)
- **deps**: update lintro (#297) (81c5d08)
- **deps**: update lintro (#296) (f3fed24)
- **deps**: update lintro (#294) (28f025f)
- **deps**: update lintro (#293) (c6c73fe)
- **deps**: update lintro (#292) (1900cee)
- **deps**: update lintro (#291) (89082b7)
- **deps**: update lintro (#290) (f53d329)
- **deps**: update lintro (#289) (01917ad)
- **deps**: update lintro (#288) (7097a81)
- **deps**: update dependency lgtm-hq/lgtm-ci to v0.59.2 (patch) (#283) (0934d13)
- **deps**: update astral-sh/setup-uv action to v9.0.0 (major) (#287) (2384cf2)
- **deps**: update lintro (#286) (89fd4fc)
- **deps**: update lintro (#284) (a09a642)

## [0.14.2] - 2026-07-20

### Changed

- **deps**: update actions/checkout action to v7.0.1 (patch) (#233) (175fc0b)
- **deps**: update lintro (#279) (d76ecc7)

### Fixed

- **ci**: update lgtm-hq/lgtm-ci to v0.59.1 to unstick auto-tag releases (#282)
  (7badb09)

## [0.14.1] - 2026-07-20

### Changed

- **changelog**: codify one commit-pointer convention for CHANGELOG entries (#268)
  (62b9fb0)
- adopt pr-labeler and semantic-pr-title callers (#273) (ff819b2)
- **deps**: update actions/setup-python action to v7.0.0 (major) (#277) (95bb0c5)
- **deps**: update lintro (#278) (7ba8476)

### Fixed

- **scripts**: replace grep bare-assert scan with AST check (#272) (bec21cd)

## [0.14.0] - 2026-07-19

### Added

- **backlog**: add backlog routing skill (#271) (63c328b)

### Changed

- **deps**: update lintro (#259) (51fe084)
- **deps**: update lintro (#258) (af0f293)
- **deps-dev**: update dependency lintro to 0.80.10 (patch) (#257) (dac7614)

## [0.13.0] - 2026-07-18

### Added

- **cli**: expose skill and sk binaries for installed gateway UX (#249) (87bdaaa)
- **gateway**: expose first-class `skill` and `sk` binaries for the installed
  gateway CLI (#243)

### Removed

- **gateway**: remove the `ai-skills` binary in favor of `skill` / `sk` (#243)

## [0.12.0] - 2026-07-18

### Added

- **gateway**: add manage_vendors CLI for SHA-pinned vendors (#248) (12fd543)

### Changed

- **deps**: update dependency lgtm-hq/lgtm-ci to v0.59.0 (minor) (#247) (9afadad)
- **deps-dev**: update dependency lintro to 0.80.9 (patch) (#254) (6d98e18)

## [0.11.1] - 2026-07-18

### Changed

- add Cursor Cloud environment setup notes to AGENTS.md (#245) (96dc061)
- **deps**: update lintro (#252) (d7a4182)
- **deps**: update lintro (#251) (8029ebc)
- **deps**: update lintro (#246) (4648008)
- **deps**: update lintro (#244) (113f89b)

### Fixed

- **ci**: repin link-check to lgtm-ci v0.54.0 and restore single-SHA lockstep (#250)
  (7380494)

## [0.11.0] - 2026-07-16

### Added

- **gateway**: add JuliusBrussee/caveman SHA-pinned vendor (#240) (3f672a5)

## [0.10.2] - 2026-07-16

### Changed

- **deps**: update dependency lgtm-hq/lgtm-ci to v0.54.0 (minor) (#225) (15b0994)
- **deps**: update actions/setup-node action to v7.0.0 (major) (#234) (2a35bdb)
- **deps**: update lintro (#235) (54d87fb)
- **deps**: update lintro (#232) (68acc6b)
- **deps**: update lintro (#229) (24e7734)
- **deps**: lock file maintenance (#228) (17c2b5b)
- **deps**: update lintro (#227) (4f8dc36)

### Fixed

- **ci**: drop removed scorecards inputs for lgtm-ci v0.54.0 (#237) (ba7194b)

## [0.10.1] - 2026-07-12

### Fixed

- **ci**: re-enable Scorecard publish_results on lgtm-ci v0.52.4 (#224) (8e4b65d)

## [0.10.0] - 2026-07-12

### Added

- **skills**: per-repo AGENTS.md/CLAUDE.md context convention (#221) (3eae062)

## [0.9.7] - 2026-07-12

### Fixed

- **ci**: treat already-published npm versions as dry-run success (#219) (1a22305)

## [0.9.6] - 2026-07-12

### Fixed

- **ci**: allowlist github-releases host for SBOM attach (#217) (24046cf)

## [0.9.5] - 2026-07-12

### Fixed

- **docs**: refresh CONTRIBUTING architecture and lgtm-ci baseline (#215) (54e99f8)

## [0.9.4] - 2026-07-12

### Fixed

- **docs**: move skill retirement records under Removed (#213) (3ef7c77)

## [0.9.3] - 2026-07-12

### Changed

- **deps**: update lintro (#210) (1dfe3d5)

### Fixed

- **docs**: sync README prose npm↔tag version pair on release (#211) (6392cdd)

## [0.9.2] - 2026-07-12

### Fixed

- **ci**: group lintro pin with py-lintro Docker digests (#208) (25860fc)

## [0.9.1] - 2026-07-12

### Fixed

- **ci**: restore green main for lintro pin and Link Check (#199) (46cbb34)

## [0.9.0] - 2026-07-12

### Added

- **gateway**: group vendor skills by path at install time (#195) (e22d4c9)

## [0.8.1] - 2026-07-12

### Fixed

- **ci**: grant pull-requests write for Link Check reusable (#193) (2f92b34)

## [0.8.0] - 2026-07-12

### Added

- **gateway**: add interactive install home/cart wizard (#190) (d69a15e)

## [0.7.1] - 2026-07-12

### Fixed

- **ci**: sync lintro pin and image digests to 0.77.1 (#186) (160d852)

## [0.7.0] - 2026-07-12

### Added

- **gateway**: use single-catalog picker with grouped skill multi-select (#183)
  (b4c0ea2)

### Changed

- **deps**: update dependency python to 3.14.6 (minor) (#172) (af2aa38)
- **deps-dev**: update dependency lintro to 0.77.2 (patch) (#184) (a7138de)

## [0.6.0] - 2026-07-11

### Added

- **gateway**: improve interactive install UX with Clack (#179) (193a79b)

## [0.5.5] - 2026-07-11

### Changed

- **ci**: adopt canonical emoji check names (#176) (6465f89)
- **ci**: add version comments to lgtm-ci pins for Renovate tracking (#170) (038be01)

### Fixed

- **gateway**: pin upstream skills CLI to published 1.x (#177) (00d2812)

## [0.5.4] - 2026-07-11

### Fixed

- **ci**: allow uploads.github.com for SBOM release attach (#167) (773100e)

## [0.5.3] - 2026-07-11

### Fixed

- **ci**: allow PyPI/astral egress for release version PR (#165) (080e4df)
- **ci**: repin lgtm-ci to v0.52.3 for SBOM contents:write (#163) (f5ba1eb)

## [0.5.2] - 2026-07-11

### Fixed

- **ci**: grant contents:write for SBOM release asset upload (#160) (06315f9)

## [0.5.1] - 2026-07-11

### Changed

- **deps-dev**: update lintro to 0.74.0 (minor) (#155) (d5dc836)

### Fixed

- **ci**: disable Scorecard API publish to unblock main (#158) (c0cfe63)

## [0.5.0] - 2026-07-11

### Added

- **skills**: add properize skill (#130) (b3f36e3)

## [0.4.0] - 2026-07-11

### Added

- **issue**: add backlog-stewardship conventions (#127) (b8e26a6)

### Changed

- **lgtm-ci**: repin test-python, align lintro, adopt version guard (#132) (37bc4e9)
- **link-check**: adopt lgtm-ci reusable link-check workflow (#131) (9e7f33a)
- **release**: add SBOM generation via lgtm-ci reusable workflow (#129) (822b622)
- **codeql**: adopt reusable-codeql for python static analysis (#128) (5ccaae5)
- **scorecards**: adopt reusable OpenSSF Scorecard workflow (#126) (09926bc)
- **security**: add dependency-review workflow (#125) (5060455)
- **deps**: update astral-sh/setup-uv to v8.3.2 (major) (#145) (8bf5b36)
- **deps**: update actions/setup-python to v6.3.0 (minor) (#144) (6f71ec8)

## [0.3.0] - 2026-07-10

### Added

- **gateway**: adopt existing skills-lock installs into gateway lock (#152) (6558fcd)
- **gateway**: adopt existing skills-lock installs into the gateway lockfile (#139)

## [0.2.0] - 2026-07-10

### Added

- **gateway**: add anthropics/claude-code vendor via skillRoots (#151) (ad9afb3)

- **gateway**: register anthropics/claude-code vendor via skillRoots (#138)
- **gateway**: document gateway install, vendors, locks, and npm publish (#137)

### Changed

- **gateway**: document gateway install, vendors, and escape hatches (#147) (af95a59)

## [0.1.27] - 2026-07-10

### Fixed

- **release**: allow minor bumps from feat commits (#148) (ee64ff1)
- **release**: raise version-PR `max-bump` from patch to minor so `feat`
  commits produce minor releases as documented in the PR template

## [0.1.26] - 2026-07-10

### Added

- **gateway**: gateway lockfile and update command (#146) (6f4e449)
- **gateway**: gateway lockfile plus `update` / `remove` / `list` commands (#136)

## [0.1.25] - 2026-07-10

### Added

- **gateway**: publish @lgtm-hq/ai-skills install wrapper MVP (#142) (11e11f4)
- **gateway**: SHA-pinned vendor registry with skillRoots (#141) (93abd31)

- **gateway**: add SHA-pinned vendor registry and baked skill indexes (#134)

### Changed

- **gateway**: drop design skill and retire upstream drift (#140) (8a3a93a)
- **tests**: adopt assertpy for all assertions (#96) (123deb5)

### Removed

- **gateway**: drop the design skill and retire upstream-drift vendoring in
  preparation for the gateway migration (#133)

## [0.1.24] - 2026-07-09

### Added

- **ci**: run pytest suite via CI (#97) (c3cf40b)

### Changed

- **lint**: codify root-cause-first ignore policy (#93) (2d7b4bd)
- **ci**: add lgtm-ci adoption audit and plan (#94) (3740e19)
- **deps**: update astral-sh/setup-uv to v8.3.2 (#117) (62cc9b7)

## [0.1.23] - 2026-07-08

### Added

- **readme**: revamp README with generated skills section and pin drift guards (#118) (f1e88ef)
- **docs**: generate the README skills section from bundles.yaml with hyperlinked SKILL.md entries (scripts/generate_readme.py, wired into scripts/validate.sh)
- **release**: auto-bump README release-tag pins in the version PR (scripts/update-readme-version.sh via version-update-script)

### Changed

- **docs**: revamp README — bundle sections with per-skill links, collapsible install variants and known limitations, unpinned-install warning callout

### Fixed

- **docs**: sync README bundles with bundles.yaml (stand-odin, implement-issues, test-ui-qsf were missing) and refresh stale v0.1.10 install pins

## [0.1.22] - 2026-07-06

### Added

- **ci**: add merge_group trigger for merge queue support (#113) (c38a3cd)

## [0.1.21] - 2026-07-06

### Added

- **implement-issues**: add orchestrator skill for parallel issue implementation (#109) (6a41ca7)

## [0.1.20] - 2026-07-06

### Added

- **babysit-pr**: add --merge flag for merge-queue shepherding (#108) (53ed625)

## [0.1.19] - 2026-07-06

### Added

- **analyze-project**: add ground rules, backlog/dead-surface checks, scorecard (#107) (fa81383)

## [0.1.18] - 2026-07-06

### Added

- **analyze-code**: add ground rules, repo-shape table, and supply-chain checks (#106) (9a5e1a4)

### Changed

- **design**: sync with upstream frontend-design (#92) (cf53536)
- **design**: sync `skills/design/SKILL.md` body with the rewritten upstream
  `anthropics/claude-code` frontend-design skill v1.1.0 (studio-brief framing,
  two-pass plan/critique process, writing-for-design section); refreshed the
  skill description to match the new intent and regenerated `AGENTS.md` (#82)

## [0.1.17] - 2026-07-06

### Changed

- **deps**: update digest (#46) (6bfd56d)
- **deps**: update actions/checkout to v7.0.0 (major) (#74) (3fde4ea)

### Fixed

- **ci**: grant release failure-reporting permissions to callers (#99) (3faa362)
- **ci**: repin lgtm-ci and adopt release fixes (#98) (85de1e2)

## [0.1.16] - 2026-07-05

### Features

- **ci**: track upstream frontend-design drift (#81) (09a39a6)

### Previously Unreleased

- **ci**: track upstream `anthropics/claude-code` frontend-design drift (#18):
  weekly `upstream-drift` workflow runs `scripts/check_upstream_drift.py`
  (normalized body compare, idempotent tracking issue); `upstream` provenance
  block in `skills/design/SKILL.md` frontmatter; `validate_skills.py` now
  validates `upstream` blocks and requires the tracking workflow for skills
  that declare one

## [0.1.15] - 2026-07-05

### Bug Fixes

- **ci**: add pr-auto-assign workflow (#77) (21c7a11)

### Documentation

- **readme**: document install limitations and retired-skill cleanup (#79) (6ce33f8)

## [0.1.14] - 2026-07-05

### Features

- **stand-odin**: add Odin coding standards skill (#78) (456e4e4)

### Previously Unreleased

- **skills**: add `stand-odin` Odin coding standards skill — idiomatic `or_else`
  / `or_return` error handling, allocator discipline, naming conventions, and
  `core:testing` guidance as compact Don't/Do pairs (#36)

## [0.1.13] - 2026-07-05

### Features

- **stand-general**: add writing-time DRY and pre-implementation guidance (#76) (d612455)

## [0.1.12] - 2026-07-05

### Features

- **skills**: add idiom don't/do pairs to stand-py and stand-rust (#80) (50d2544)

### Other Changes

- **deps**: bump msgpack to 1.2.1 (Dependabot high: OOB read) (#75) (fab0052)

## [0.1.11] - 2026-07-05

### Features

- **analyze-code**: add LLM-typical idiom smells and duplication scan (#72) (67884cd)
- **security**: add release integrity manifest, pinned-install guidance, and skill content policy (#63) (5c448cd)
- **skills**: mark Claude-only skills and portable cross-refs (#65) (d37b99f)

### Bug Fixes

- **skills**: resolve cross-skill contradictions (#62) (6eb7e73)
- **validate**: validate frontmatter values via Python --check gate (#64) (1da014f)

### Other Changes

- **repo**: gitignore skills-CLI artifacts and re-lock version (#61) (2585c48)
- **skills**: slim project-locked mega-skills (lintro-add, turbo-add, turbo-verify, test-ui) (#66) (6371d57)

### Removed

- **skills**: retire dashboard-redesign skill (#60) (998416c)
- **skills**: retire dashboard-redesign skill (finished-project context dump) (#55)

### Previously Unreleased

- **skills**: resolve five cross-skill contradictions (#54): remove `test`'s dangling
  `/stand-general` coverage-report claim (coverage rule now owned inline by `test`);
  replace `lintro-add`'s banned `verify-manifest-sync.py` references with the
  `generate-tool-versions.py --check` pattern per `stand-ci`; add explicit
  tool-development exception to `lint`'s `--tools` ban (covers `lintro-add` /
  `lintro-verify` workflows); point `turbo-verify` and `turbo-add` stale
  BaseLayout.astro fix advice at data-driven `theme-meta.ts`; align `commit`'s Raycast
  test guidance with `raycast` (Vitest optional, `bun run dev` smoke test, drop
  `ray test`)

## [0.1.10] - 2026-07-02

### Features

- **install**: add grouped marketplace installer UX (#51) (90178f5)

## [0.1.9] - 2026-07-02

### Features

- **skills**: add babysit-pr skill for autonomous PR shepherding (#48) (26f74bb)

### Other Changes

- **deps**: update digest (#45) (512bfb6)

## [0.1.8] - 2026-06-06

### Features

- **skills**: split review into coderabbit and greptile skills (#42) (9172968)

### Documentation

- **readme**: fix skills update and document selective install (#40) (84c36c3)

### Removed

- **skills**: remove `review` skill — not backward-compatible; invoke `/coderabbit`
  and `/greptile` instead

### Previously Unreleased

- **skills**: add `greptile` skill for Greptile CLI pre-push review
- **skills**: add `coderabbit` skill — replaces `review` with rewritten CodeRabbit
  CLI docs (`--agent` instead of deprecated `--prompt-only`; `doctor`, `findings`,
  committed vs uncommitted scope)
- **skills**: document dual pre-push workflow (`/greptile` + `/coderabbit`) in
  `stand-general` and `pr-raycast`

## [0.1.7] - 2026-06-04

### Features

- **skills**: add pr-raycast skill and streamline raycast skill (#38) (7cbeb42)

## [0.1.6] - 2026-05-26

### Features

- **skills**: deduplicate lint/commit/test rules across stand-general, commit, and lint (#30) (b156cd4)

## [0.1.5] - 2026-05-26

### Features

- **skills**: make design skill actionable with concrete constraints (#29) (764232a)

## [0.1.4] - 2026-05-26

### Features

- **skills**: deduplicate testing guidance across test, stand-py, and stand-ts (#31) (b0344c5)

## [0.1.3] - 2026-05-26

### Features

- **skills**: sharpen analyze-* skills into procedural workflows (#28) (dbb0b96)

### Other Changes

- **deps**: update digest (#23) (c8f63fa)

## [0.1.2] - 2026-05-24

### Features

- **skills**: review stand-* skills, add Rust, centralize linting (#20) (80f7f63)

### Other Changes

- **deps**: update digest (#17) (75486ca)
- align reusable lgtm-ci workflows (#15) (dfa5fec)
- **deps**: update ghcr.io/lgtm-hq/py-lintro digest (#5) (3e49605)

## [0.1.1] - 2026-05-12

### Bug Fixes

- **deps**: rely on org Renovate preset for Actions automerge (#12) (35e7b64)

### Documentation

- **readme**: add badges, npx skills install, architecture, and release pins (#11) (0e9dca6)

### Other Changes

- **deps**: update digest (#6) (e92c658)

### Previously Unreleased

- community docs: `CONTRIBUTING.md`, `SUPPORT.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`
- `.editorconfig` aligned with other LGTM-HQ repos (Markdown / YAML / JSON spacing)
- README: prefer **Bun** (`bunx`) for the `skills` CLI; document **npm** / **pnpm**
  equivalents
- README: drop hardcoded skill count; **SECURITY.md** lists both security contacts;
  bug report repro steps show explicit `bunx` / `npx` / `pnpm dlx` commands

## [0.1.0] - 2026-05-12

### Features

- migrate canonical skills and add agents index (#2) (9bb67a3)

### Bug Fixes

- **ci**: pin lgtm-ci reusable release workflows to published SHA (#7) (4ad294b)

### Other Changes

- **changelog**: add initial CHANGELOG for release automation (#8) (df92a2d)
- adopt lgtm-ci workflows (#3) (7bc2d87)
- bootstrap base files and GitHub templates (#1) (90355b0)
- Initial commit (193c30e)

### Previously Unreleased

- Bootstrap base files and GitHub templates ([#1])
- Migrate canonical Agent Skills tree and regenerate AGENTS index ([#2])
- CI with py-lintro image, `scripts/validate.sh`, and pytest coverage ([#3])
- Pin `lgtm-hq/lgtm-ci` reusable release workflows to commits present on GitHub ([#7])

[Unreleased]: https://github.com/lgtm-hq/ai-skills/compare/v0.37.0...HEAD
[0.37.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.36.0...v0.37.0
[0.36.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.35.1...v0.36.0
[0.35.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.35.0...v0.35.1
[0.35.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.34.1...v0.35.0
[0.34.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.34.0...v0.34.1
[0.34.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.33.0...v0.34.0
[0.33.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.32.0...v0.33.0
[0.32.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.31.0...v0.32.0
[0.31.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.9...v0.31.0
[0.30.9]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.8...v0.30.9
[0.30.8]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.7...v0.30.8
[0.30.6]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.5...v0.30.6
[0.30.5]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.4...v0.30.5
[0.30.4]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.3...v0.30.4
[0.30.3]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.2...v0.30.3
[0.30.2]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.1...v0.30.2
[0.30.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.30.0...v0.30.1
[0.30.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.29.1...v0.30.0
[0.29.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.29.0...v0.29.1
[0.29.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.28.0...v0.29.0
[0.28.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.27.0...v0.28.0
[0.27.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.26.0...v0.27.0
[0.26.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.25.0...v0.26.0
[0.25.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.24.0...v0.25.0
[0.24.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.23.0...v0.24.0
[0.23.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.22.1...v0.23.0
[0.22.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.22.0...v0.22.1
[0.22.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.21.0...v0.22.0
[0.21.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.20.0...v0.21.0
[0.20.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.19.0...v0.20.0
[0.19.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.18.0...v0.19.0
[0.18.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.17.0...v0.18.0
[0.17.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.16.1...v0.17.0
[0.16.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.16.0...v0.16.1
[0.16.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.15.0...v0.16.0
[0.15.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.14.2...v0.15.0
[0.14.2]: https://github.com/lgtm-hq/ai-skills/compare/v0.14.1...v0.14.2
[0.14.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.14.0...v0.14.1
[0.14.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.13.0...v0.14.0
[0.13.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.12.0...v0.13.0
[0.12.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.11.1...v0.12.0
[0.11.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.11.0...v0.11.1
[0.11.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.10.2...v0.11.0
[0.10.2]: https://github.com/lgtm-hq/ai-skills/compare/v0.10.1...v0.10.2
[0.10.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.10.0...v0.10.1
[0.10.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.9.7...v0.10.0
[0.9.7]: https://github.com/lgtm-hq/ai-skills/compare/v0.9.6...v0.9.7
[0.9.6]: https://github.com/lgtm-hq/ai-skills/compare/v0.9.5...v0.9.6
[0.9.5]: https://github.com/lgtm-hq/ai-skills/compare/v0.9.4...v0.9.5
[0.9.4]: https://github.com/lgtm-hq/ai-skills/compare/v0.9.3...v0.9.4
[0.9.3]: https://github.com/lgtm-hq/ai-skills/compare/v0.9.2...v0.9.3
[0.9.2]: https://github.com/lgtm-hq/ai-skills/compare/v0.9.1...v0.9.2
[0.9.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.7.1...v0.8.0
[0.7.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.5.5...v0.6.0
[0.5.5]: https://github.com/lgtm-hq/ai-skills/compare/v0.5.4...v0.5.5
[0.5.4]: https://github.com/lgtm-hq/ai-skills/compare/v0.5.3...v0.5.4
[0.5.3]: https://github.com/lgtm-hq/ai-skills/compare/v0.5.2...v0.5.3
[0.5.2]: https://github.com/lgtm-hq/ai-skills/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.27...v0.2.0
[0.1.27]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.26...v0.1.27
[0.1.26]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.25...v0.1.26
[0.1.25]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.24...v0.1.25
[0.1.24]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.23...v0.1.24
[0.1.23]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.22...v0.1.23
[0.1.22]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.21...v0.1.22
[0.1.21]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.20...v0.1.21
[0.1.20]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.19...v0.1.20
[0.1.19]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.18...v0.1.19
[0.1.18]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.17...v0.1.18
[0.1.17]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.16...v0.1.17
[0.1.16]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.15...v0.1.16
[0.1.15]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.14...v0.1.15
[0.1.14]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.13...v0.1.14
[0.1.13]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.12...v0.1.13
[0.1.12]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.11...v0.1.12
[0.1.11]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.10...v0.1.11
[0.1.10]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.9...v0.1.10
[0.1.9]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.8...v0.1.9
[0.1.8]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.7...v0.1.8
[0.1.7]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.6...v0.1.7
[0.1.6]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/lgtm-hq/ai-skills/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/lgtm-hq/ai-skills/releases/tag/v0.1.0
[#1]: https://github.com/lgtm-hq/ai-skills/pull/1
[#2]: https://github.com/lgtm-hq/ai-skills/pull/2
[#3]: https://github.com/lgtm-hq/ai-skills/pull/3
[#7]: https://github.com/lgtm-hq/ai-skills/pull/7
