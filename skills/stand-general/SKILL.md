---
name: stand-general
description: Global coding standards for all projects and languages. Use when writing any code or public documentation. Covers linting with lintro, testing with coverage, semantic commits, PR creation, and pre-push AI review with coderabbit, greptile, and lintro review CLIs.
---

# Coding Standards

Global standards that apply to all projects and languages.

## Single Source of Truth

Any value defined in one place and consumed in another should be referenced, not copied.
Applies to versions, paths, URLs, schema constants, and configuration.

- If two files would need to be updated in lockstep, the second is a derived artifact —
  generate it, don't hand-maintain it.
- CI verification of two files agreeing is a smell: the right pattern is
  run-the-generator + `git diff --exit-code`, not parse-and-compare.
- Hand-maintained mirrors of canonical sources rot silently. The cost of a small
  generator is always lower than the cost of recurring drift bugs.

## Before You Write

Before implementing utility logic (file traversal, string parsing, config lookup,
error wrapping), search the codebase for an existing implementation.

- Found a close match? Import or extend it instead of reimplementing.
- Same pattern already in 2+ files? Extract it to a shared module before adding
  a third instance.
- Duplication accumulates one compliant PR at a time — prevent it at writing time
  rather than relying on later audits.

## Pre-Implementation

Answer three questions before creating a new file, module, or significant function:

1. **Does this logic already exist?** Search first; reuse beats rewrite.
2. **Is this the right module?** An existing module growing too large is a signal
   to refactor it, not to create a parallel module beside it.
3. **Will this create duplication later?** If similar future cases are foreseeable,
   put the logic in a shared location from the start.

## Architectural Awareness

When adding a module or significant function:

- Confirm it fits the layer it lives in, and that its dependency direction matches
  the existing architecture.
- Every new dependency arrow between modules must be intentional — never a
  side effect of convenient imports.
- A module growing past ~300–400 lines is a signal to split it along
  responsibility boundaries.

## Dependency Update Triage (Renovate/Dependabot)

- **Merge safe green bumps.** For breaking major bumps, fix and migrate —
  never just close the PR to dodge the work.
  - Don't: close a failing Astro 6→7 Renovate PR because `@astrojs/tailwind`
    no longer builds.
  - Do: migrate to the replacement (`@tailwindcss/vite`) in the same PR, then
    merge.
- **Green doesn't mean safe.** On a repo where CI doesn't cover every path, a
  green PR can still be broken in the un-CI'd parts. Validate those parts
  locally before merging, not just the parts CI checks.
- Backlog handling for dependency issues/PRs (closing, repurposing,
  announcing changes): follow the `issue` skill's Backlog Stewardship section.

## Per-repo agent context (`AGENTS.md` / `CLAUDE.md`)

Every target repo may carry a standing context file that assessment and
implementation skills load automatically. **Precedence:** if both
`AGENTS.md` and `CLAUDE.md` exist, `AGENTS.md` is authoritative — apply it
and do not also apply conflicting `CLAUDE.md` instructions. If only one
exists, use that file. If both exist and their requirements conflict in a
way that blocks safe progress, stop and ask the user which wins rather than
guessing. When present, treat its standards, constraints, and contract as
**binding** for the session — do not re-type them from chat memory.

### Expected sections

Write the file so the **per-repo delta is only the repo facts**. Put recurring
org-wide rules in an org preset section (or point at a shared org doc) rather
than copying them into every repo.

1. **House standards pointers** — toolchains (e.g. `uv` / `bun` / `lintro`),
   lint entry point, CI source / reusable workflows, model repos to copy
   conventions from, and any org-managed ruleset notes.
2. **Contract / operating agreement** — autonomy level, merge policy (who
   merges, squash vs queue, signed commits), babysit/review expectations, and
   how the agent should surface vs keep going.
3. **Standing constraints** — safety limits (e.g. no paid LLM API calls during
   assessment), scope rules, storage limits (e.g. local SQLite only), and
   no-side-effects rules for assessment-only work.
4. **Org preset** — recurring org-wide rules referenced once so each repo file
   stays short; only repo-specific product/org facts belong outside this
   section.

### Consumers

At start of a run, these skills read the target repo's `AGENTS.md` /
`CLAUDE.md` when present and apply it as binding context:

- `analyze-project`
- `implement-issues`
- `babysit-pr`

Missing the file is fine — fall back to chat instructions and `stand-*`
skills. Do not invent standing constraints that are not in the file or the
user's message.

## Cross-cutting References

- Linting and formatting: follow the `lint` skill
- Ignoring lint issues: follow the `lint` skill (Rules section)
- Testing: follow the `test` skill
- Commits: follow the `commit` skill
- Pull requests: follow the `pr` skill
- Pre-push AI review (CodeRabbit): follow the `coderabbit` skill
- Pre-push AI review (Greptile): follow the `greptile` skill
- Pre-push AI review (lintro): follow the `lintro-review` skill
- Per-repo standing context: see **Per-repo agent context** above

## Pre-push & PR review workflow

**Run local review before push:**
`lint → test → commit → [greptile ‖ coderabbit ‖ lintro-review] → pr`.

- Run available CLIs in parallel (`‖`). Do **not** wait on Greptile/CodeRabbit rate
  limits — `lintro-review` is the review of record for the push.
- Fix valid local findings and optionally verify changed code. Never re-run any review
  CLI on unchanged code.
- CI remains the merge-time confirmation.

### PR review depth (path-based; trial policy — revisit after 2-week trial)

Apply trial depth only in opted-in repos; preserve stricter repo rules. Use the repo's
own path map / agent context to classify paths (mixed or unclear scope takes the higher
tier). Re-review material changes in either tier. A missing required review remains
pending and never counts as success.

| PR change scope (per repo path map) | Required review rigor                                       | Re-review rule                                                                                                      |
| ----------------------------------- | ----------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| **High-risk paths**                 | Automated review + independent cross-model pre-merge review | Re-review only when code changed since the last reviewed SHA; focus follow-up rounds on the delta and open findings |
| **Standard / low-risk paths**       | Single automated review pass                                | Skip extra council rounds on trivial lint/typo follow-ups                                                           |

### AI review finding triage (separate discovery cost from merge cost)

| Finding provenance                                             | Required action                                                                                                                                                                                                             |
| -------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Introduced or materially worsened by this PR**               | Fix in this PR before merge                                                                                                                                                                                                 |
| **Pre-existing, unrelated to this PR** (verified against base) | Reuse an existing issue or file a backlog issue (`issue` skill) when authorized, link it in the thread, resolve, and do **not** expand PR scope; without write authority, report the follow-up without posting or resolving |
| **Disproved false positive**                                   | Verify against code, cite `file:line` evidence, and resolve                                                                                                                                                                 |
| **Unverified or uncertain provenance**                         | Investigate and leave open until verified                                                                                                                                                                                   |

## Human-facing documentation

Apply this standard to public READMEs and docs in `ai-skills`, `py-lintro` and
`lgtm-ci`. Link each repository's contributor guide to this section. Write for
someone deciding whether to install the project and trying it for the first time.

### README acceptance checks

- Aim for 150 lines or fewer. Fail above 200. Count the entire source after
  generation, including comments, tables and blank lines.
- Put the first fenced example by line 40. A reader with the stated prerequisites
  must get a visible result in 60 seconds. Give them at most three commands in
  ten lines. Test a clean copy and show the expected result.
- Keep prose blocks to four source lines and sentences to 25 words. Give each
  fact one home. Link to it wherever else a reader might need it.
- Limit each table to seven data rows and four columns. Give columns descriptive
  headers. Move longer comparisons to a guide.
- Put breaking notices in the changelog, legacy instructions in a migration
  guide, issue numbers in the tracker and repository layouts in the contributor
  guide. Keep all four out of the README.
- For a trim, include a **Moved to** table in the PR. Map each removed section
  to a working destination and heading. Explain any deletion with no replacement.

Run markdownlint on the generated result. Use its Markdown tokens to check fence
positions, command counts, block lengths, tables, headings and alerts. Use Vale
for sentence length and retired terms. Have CI flag the 150-line target and fail
on the hard cap or a rule violation. Check the migration links before merging.

### Accessible visuals

Meet WCAG 2.1 and 2.2 AA. Keep emoji out of H2 headings so screen readers and
heading links have predictable text. Pair colors and icons with words such as
"Yes", "Bundled" or "Unavailable". Use only GitHub alerts for notices, at most
two per README and three lines each, including the marker.

Check badge text against each background, including the label, in every state.
Use hex colors with at least 4.5:1 contrast, or replace the badge with a Markdown
link. Supply light and dark diagram sources in `<picture>`, a fallback image
with meaningful alt text and a text explanation of the decision or flow.

### Docs site release checks

Build with plain Astro, `@lgtm-hq/turbo-themes` and Pagefind. Exclude
`docs/internal/` before creating routes, search indexes or machine-readable
outputs. Require four CI checks on the production build.

1. Run static checks and test text against its rendered background in both
   themes. Require at least 4.6:1 contrast for site text.
2. Run Lychee over the built pages and fail on broken links or fragments.
3. Run Playwright with axe for WCAG 2.1 and 2.2 AA in light and dark themes at
   both 390px and 1280px. Require zero violations. Check keyboard navigation,
   visible focus and reflow manually too.
4. Require Lighthouse scores of at least 95 for accessibility, best practices
   and SEO, and at least 90 for performance.
