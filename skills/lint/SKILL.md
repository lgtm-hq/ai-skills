---
name: lint
description: >-
  Run linting and formatting. Prefer `uv run lintro chk` for checks and
  `uv run lintro fmt` for formatting when lintro is available; fall back to native
  tools only when lintro is unavailable or another skill documents a follow-up pass
  (e.g. raycast).
---

# Lint

## Tooling

Prefer [lintro](https://github.com/lgtm-hq/py-lintro) for linting and formatting.
When available, use `uv run lintro chk` and `uv run lintro fmt`.

If lintro is unavailable, fall back to the language's native bundled tools (ruff,
black, clippy, rustfmt, eslint, bandit, etc.). Another skill may document an
additional pass after lintro (for example, `raycast` runs `npm run lint` after
lintro — Raycast rules take precedence for extension-specific checks).

## Commands

- `uv run lintro fmt` — format code
- `uv run lintro chk` — check code for issues
- `uv run lintro tst` — run tests

## Rules

- **CRITICAL: NEVER run `lintro chk --tools ...` (targeted/filtered checks).** Always run
  the full `uv run lintro chk` without `--tools`. Filtered runs silently skip tools and
  miss issues.
  - **Exception:** single-tool runs (`--tools <tool>`) are permitted only when
    developing or verifying that specific lintro tool (the `/lintro-add` and
    `/lintro-verify` workflows). Even then, a full `uv run lintro chk` is still
    required before committing.
- **Before commit, the full check (Lintro, or native tools when Lintro is unavailable
  and not required) must exit 0 with zero in-scope findings. Before merge, all required
  gates must pass. Missing required verdicts block merge.**
- **Triage findings by scope and risk:**

| Situation                                                                                                            | Required action                                                                                                                |
| -------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ |
| **Introduced or worsened anywhere, or any finding in a touched file**                                                | Fix in this PR before merge (zero issues on touched files)                                                                     |
| Finding in **unrelated files** blocking a **required gate / CI**                                                     | Fix in this PR or rebase onto clean `main` — never waive a failing required gate                                               |
| Any **verified pre-existing advisory finding in unrelated files** (does not fail required gates, with base evidence) | Do **not** expand PR scope; track separately with path, rule code, and base evidence (link issue in PR; never leave untracked) |
| **No reasonable root-cause fix** exists                                                                              | Use the narrowest inline ignore per the Ignore Policy below                                                                    |

- **Ignore policy (last resort only):**
  1. Fix the root cause first (`# noqa`, `# type: ignore`, `# nosec`, `# nosemgrep`,
     `# yamllint disable-line` are last resort).
  2. Scope to one rule code on one line **with an inline justification**
     (`# nosec B603 - fixed argv list, no shell`). Unjustified ignores are rejected.
  3. File-level or config-wide ignores require a documented exception (e.g.,
     `CONTRIBUTING.md`). **Never expand a shrink-only ratchet or frozen baseline**
     (structural ruff baseline, `ignore_imports`, duplicate-code count) — those may only
     shrink.

## Usage

1. Run `uv run lintro fmt` (scope to touched paths if unrelated files would trigger
   out-of-scope rewrites; otherwise run repo-wide).
2. Run full `uv run lintro chk` (or native tools if lintro is unavailable and not required).
3. Triage every finding using the table above, then re-run the same full check until it
   exits 0 with zero in-scope findings before commit, and verify all required gates pass
   (no missing required verdicts) before merge.
