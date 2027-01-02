---
name: pr-raycast
description: Prepare and open a pull request to raycast/extensions. Use when the user asks to open, submit, or get ready for a Raycast Store extension PR — not for general extension coding.
---

# Raycast Extension PR

## Scope

Use when the user wants to **prepare, validate, or open a PR** to
[raycast/extensions](https://github.com/raycast/extensions).

For extension code, lint rules, and store checklist details, use **`raycast`**. For
generic `gh pr create` mechanics, use **`pr`**.

## Related skills

| Skill           | Role                                           |
| --------------- | ---------------------------------------------- |
| `raycast`       | Lint order, store checklist, code patterns     |
| `lint`          | File-scoped `lintro fmt/chk` (first pass)      |
| `commit`        | Signed semantic commits, history restructuring |
| `rebase`        | Sync onto `upstream/main`                      |
| `greptile`      | Pre-push Greptile CLI (max 2 runs)             |
| `coderabbit`    | Pre-push CodeRabbit CLI (max 2–3 runs)         |
| `lintro-review` | Pre-push `lintro review` AI diff pass          |

## Checklist

```text
- [ ] Rebase: 0 behind upstream/main
- [ ] Validate: file-scoped lintro + npm run lint/build/validate (all pass)
- [ ] Commits: signed, logical groups, no private tracker IDs (see commit skill)
- [ ] Store checklist: raycast skill (icon, screenshots, CHANGELOG, lockfile)
- [ ] Pre-push AI review: [greptile ‖ coderabbit ‖ lintro-review]; fix or note skips
- [ ] Manual smoke test: bun run dev
- [ ] Push fork → open PR → post breakdown, how-to-test, and contributor comments
```

## 1. Rebase & validate

```bash
git fetch upstream && git rebase upstream/main
git rev-list --left-right --count upstream/main...HEAD   # 0 N

# Scope lintro to changed files in sparse raycast/extensions checkouts;
# root `lintro fmt`/`chk .` stalls on the monorepo and prompts without CI=true.
CI=true lintro fmt <changed-files> --no-log </dev/null
CI=true lintro chk <changed-files> --no-log </dev/null

cd extensions/<name>
npm run lint && npm run build && npm run validate
```

Run `npm run build` before `tsc --noEmit` on a fresh checkout so `raycast-env.d.ts`
exists. Abort on failure. Do not push until green.

## 2. Commit history

Signed (`git commit -S`), semantic, imperative. Never include private tracker issue
numbers in branch names, commit messages, or PR text. New extensions: files should be
`A`, not `M`.

Suggested order for new extensions: scaffold → lib → UI → entry point → tests → docs.

Restructure after squash:

```bash
git reset --soft upstream/main && git reset HEAD
# commit in groups; verify: git diff <squash-sha> HEAD --stat is empty
```

## 3. Pre-PR audits

**Store checklist** — full list in `raycast` skill. Spot-check:

```bash
node -e "console.log(require('./package.json').keywords.length)"  # ≤12
head -3 CHANGELOG.md                                               # {PR_MERGE_DATE}
rg 'interface Preferences' src/                                    # none
git ls-files package-lock.json 'bun.lock*' yarn.lock pnpm-lock.yaml
```

**Common Greptile findings:** manual Preferences types, shell/`AppleScript` file ops,
`unlink()` on user files, ungated debug logs, inaccurate CHANGELOG, icon invisible on
dark UI.

**Pre-push AI reviews (run in parallel when available):**

- **Greptile CLI:** `greptile review -b main --agent` (max 2 runs)
- **CodeRabbit CLI:** `coderabbit review --agent --type committed --base main` (max
  2–3 runs per change set)
- **Lintro AI review:** `lintro review --base origin/main --path extensions/<name>`

## 4. Open PR

Keep the PR body scannable for human reviewers: exact-model disclosure first, plain
summary and visuals next, technical detail folded into `<details>`, and file counts in
a separate comment.

```bash
git push -u origin HEAD

gh pr create \
  --repo raycast/extensions \
  --head <fork>:<branch> \
  --base main \
  --title "<type>(<extension>): concise summary" \
  --body "$(cat <<'EOF'
> [!NOTE]
> **AI disclosure:** This change was developed with AI assistance (<exact model names and review tools used, e.g. Gemini 4 Neon, GPT-6.3 Astra, Claude Opus 5.6, CodeRabbit CLI, Lintro review>), with my guidance on the design, scope and testing. All code was reviewed and validated by me, including manual testing in Raycast.

## Description

### What's Changing

[One or two plain sentences on what changed and why, plus up to four short bullets without file, class, or test names.]

### Worth knowing

[Include only when there is a caveat, limit, risk, or unverified step.]

**Type:** fix (patch) · **Breaking:** no

## Screencast

[Before/after Markdown table for diagnostic/list output, or tightly cropped Raycast screenshots when the UI look changed. Skip if nothing visible changed.]

## Checklist

- [x] I read the [extension guidelines](https://developers.raycast.com/basics/prepare-an-extension-for-store)
- [x] I read the [documentation about publishing](https://developers.raycast.com/basics/publish-an-extension)
- [x] I ran `npm run build` and [tested this distribution build in Raycast](https://developers.raycast.com/basics/prepare-an-extension-for-store#metadata-and-configuration)
- [x] I checked that files in the `assets` folder are used by the extension itself
- [x] I checked that assets used in the `README` are located outside the metadata folder if they were not generated with our `metadata` tool

<details>
<summary>Technical details: root causes and verification</summary>

[Root causes, architecture notes, and verification command results.]

</details>
EOF
)"
```

Do **not** use `gh pr create --fill`. In the `> [!NOTE]` **AI disclosure** callout, name
the exact models used rather than generic family names. Keep `raycast/extensions`'s
`## Description`, `## Screencast`, and `## Checklist` headings visible and tick items
honestly.

## 5. Post-PR comments

Add separately after opening:

1. **File breakdown** — Category / Count / Description table, ASCII distribution bar,
   and implementation layout table (keep file counts out of the PR body)
2. **How to test** — prerequisites, `bun run dev`, **sample data or config**, and
   smoke-test steps
3. **Contributor attribution / invite** (when applicable) — direct thank-you or
   collaboration note to an external reporter/contributor in its own comment rather
   than inside the PR description

Reviewers need sample data or credentials to test — always provide one.

## Review feedback

1. `npm run validate` → signed commit → push
2. Reply on threads; re-request review if needed

Stale: 14 days idle → stale; 21 days → auto-close.
