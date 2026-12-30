---
name: lintro-add
description: Guide for adding new linting/formatting tools to lintro. Use when implementing shellcheck, shfmt, sqlfluff, taplo, semgrep, gitleaks, or any new tool plugin.
---

# Adding a New Tool to Lintro

Start with the closest existing tool and follow its path from discovery to a
real diagnostic. Read its implementation, tests and sample inputs together.
Check `docs/contributing/adding-a-new-tool.md` against the current source.
If the guide or the final review checklist disagrees with the source, follow
the current implementation and its tests.

## Choose a reference

Use the examples below for implementation. Follow ShellCheck for tests and
samples. Some older tools have exemptions in `tests/unit/test_tool_completeness.py`
that do not apply to a new plugin.

- For a check without fixes, see `lintro/tools/actionlint/definition.py`
  or `lintro/tools/hadolint/definition.py`.
- For automatic fixes, see `lintro/tools/ruff/definition.py` or
  `lintro/tools/black/definition.py`.
- For security scanning, see `lintro/tools/bandit/definition.py` or
  `lintro/tools/semgrep/definition.py`.
- For shell tools, see `lintro/tools/shellcheck/definition.py` or
  `lintro/tools/shfmt/definition.py`.

## Register the plugin

1. Add a `ToolName` in `lintro/enums/tool_name.py`. Keep the public name in
   `ToolDefinition`. Use underscores for the package and manifest name when
   the public name has hyphens, as in `astro-check` and `astro_check`.
2. Create `lintro/tools/<tool>/__init__.py` and
   `lintro/tools/<tool>/definition.py`. Put `@register_tool` on the
   `BaseToolPlugin` subclass in `definition.py`. Follow the reference for
   imports and exports. Package discovery requires `__init__.py`. Export the
   plugin and public helpers there and keep tool code independent of `lintro.ai`.
3. Set `claims`, `reads_tree`, `partitionable` and `can_fix` to match how the
   tool reads and changes files. Declare its options, native configuration
   and file patterns. Combine flags such as
   `ToolType.LINTER | ToolType.FORMATTER` only when both apply.
4. Use the shared preparation and subprocess helpers. Return early when
   `prepare` gives you a `ToolResult`. Pass `ctx.rel_files` as separate arguments
   to preserve spaces and protect option-like names. Distinguish no matching
   files, failed execution, partial results and a completed check with no findings.
5. For structured diagnostics, add `__init__.py`, `<tool>_issue.py` and
   `<tool>_parser.py` under `lintro/parsers/<tool>/`. Export the `BaseIssue`
   subclass and parser. Reuse the unified formatter. For rule links, implement
   `doc_url` and add a template in `lintro/enums/doc_url_template.py`.

Update the package checks and import rules together.

- Add `lintro/tools/<tool>` to `include` under `[tool.lintro.pylint]` in
  `pyproject.toml` and to `GATE_PACKAGES` in
  `tests/unit/test_duplicate_code_baseline.py`. Keep the duplicate-code
  baseline at zero.
- In the `layers` contract under `[[tool.importlinter.contracts]]`, add the three
  `ignore_imports` entries from `lintro.tools.<tool>.definition` to
  `lintro.plugins.base`, `lintro.plugins.protocol` and `lintro.plugins.registry`.

## Choose the version source

Add installation metadata, languages and `version_command` in
`lintro/tools/manifest.src.json`. Match the `tags` to the plugin's `ToolType`
flags. **Leave the version key out of the tool entry.** Keep the top-level
schema version intact.

- For a bundled Python package, add the dependency to the appropriate group
  in `pyproject.toml`, map it in `PYPI_PACKAGE_OWNERS` in
  `lintro/_tool_packages.py` and refresh the lock with uv.
- For an npm package, pin it in `package.json`, map it in
  `NPM_PACKAGE_OWNERS` in the same module and update the lock with Bun.
- For standalone binaries, Cargo and rustup, use `TOOL_VERSIONS` in
  `lintro/_tool_versions.py`. Check the update rules in `renovate.json`
  and add a manager if the pin needs one.
- Check isolated tools separately. Semgrep uses `requirements-semgrep.in`
  and the committed `requirements-semgrep.txt` lock. Rebuild that lock with
  `scripts/ci/compile-semgrep-lock.sh` after changing its input. The version
  generator maps Semgrep to this lock in `REQUIREMENTS_PYPI_SOURCES` in
  `lintro_build/versions/generate.py`. Checkov uses `TOOL_VERSIONS`.

Use `get_min_version` in the plugin and verify the actual command, including
tools that use `version` instead of `--version`. Inspect
`lintro/tools/core/version_parsing.py` for the appropriate parser and
add an install hint for each version key and alias in `get_install_hints`
in `lintro/tools/core/version_checking.py`. Only add a simple pattern if
the version output fits it.

Run `just generate` to regenerate the manifest, versions and discovery index.
Leave these generated files uncommitted. Doctor reads the manifest registry.
Check the generated command there if the version probe fails.

## Check distribution and coverage

- If the installer supplies the executable, check the help, supported tools,
  installation and verification lists in `scripts/utils/install-tools.sh`.
  Preserve download verification and the supported platform checks.
- For container tools, check installation and verification in
  `docker/tools.Dockerfile`. If the pinned tools image lacks a new binary,
  add it to the root `Dockerfile` list for `install-tools.sh --docker --tools`.
  Build the app image and set `IMAGE` to its tag when running
  `scripts/ci/verify-image-manifest-tools.sh`. Also check that the non-root
  user can run the tool.
- For a Homebrew dependency, check the tap's `formulas/lintro.yml`.
  Coordinate any required tap change separately. The formula files are
  generated.
- Configure the tool to check real repository files in the same PR.
  If none match, explain why in `scripts/ci/dogfood-skip-allowlist.yaml`.
- Add a heading in `docs/configuration.md`, an installation note in
  `docs/getting-started.md` and `docs/tool-analysis/<slug>-analysis.md`.
  Run `uv run python scripts/generate-readme-tool-summary.py` and include
  the updated README.

## Cover the new tool

- Test the parser under `tests/unit/parsers/` and the plugin under
  `tests/unit/tools/<tool>/`. Cover failures, missing tools and partial
  reports. For tools that modify files, test fixes and rechecks.
- Put clean and failing inputs in `test_samples/tools/<lang>/<tool>/`.
  Stage them in a temporary directory, preserving any required structure.
  Use `tests/integration/tools/<tool>/` or
  `tests/integration/tools/test_<tool>_integration.py` for real executable tests.
  Use the shared `require_tool` guard for optional executables.
- Update `EXPECTED_TOOL_COUNT` in `tests/unit/plugins/test_tool_claims.py`.
  Record whether the plugin fixes files in
  `tests/unit/plugins/test_option_like_paths.py`. Cover subprocess failures
  and JSON handling in `tests/unit/tools/test_failed_run_contract.py`.
  Explain any inapplicable case in the corresponding table.

## Verify the result

Run `just generate`, `uv run lintro tools` and `uv run lintro doctor`.
Confirm discovery, the expected version and installation instructions.

Run the relevant tests with coverage. For ShellCheck, use the following
command from the repository root.

```bash
uv run pytest tests/unit/parsers/shellcheck_parser/ \
  tests/unit/tools/shellcheck/ tests/integration/tools/shellcheck/ \
  tests/unit/test_tool_completeness.py tests/unit/test_duplicate_code_baseline.py \
  tests/unit/plugins/test_tool_claims.py tests/unit/plugins/test_option_like_paths.py \
  tests/unit/tools/test_failed_run_contract.py \
  --cov=lintro.tools.shellcheck --cov=lintro.parsers.shellcheck --cov-report=term
```

Check the CLI with the executable installed. The repository excludes
`test_samples/` from linting, so copy the inputs first.

```bash
(
  set -e
  smoke=$(mktemp -d "${TMPDIR:-/tmp}/smoke.XXXXXXXX")
  trap 'rm -f -- "$smoke/shellcheck_clean.sh" "$smoke/shellcheck_violations.sh"; rmdir -- "$smoke"' EXIT
  cp test_samples/tools/shell/shellcheck/shellcheck_{clean,violations}.sh "$smoke/"
  uv run lintro chk --tools shellcheck "$smoke/shellcheck_clean.sh"
  uv run lintro chk --tools shellcheck "$smoke/shellcheck_violations.sh"
)
```

The clean file should exit 0 with no issues. The second should exit 1 and
show a location, rule code and message, such as `SC2086` for an unquoted
variable. A skipped tool does not verify the integration.

Run the full Lintro checks and tests before pushing. Verify any installation
routes that changed.

Use the `stand-py`, `test` and `commit` skills for project conventions and
`lintro-verify` for the final review.
