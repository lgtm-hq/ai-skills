---
name: issue
description: Create GitHub issues with proper formatting, labels, and AI implementation prompts. Use when asked to create an issue, report a bug, or request a feature.
---

# GitHub Issue Creation

Create well-structured GitHub issues following repository conventions.

## Issue Title Format

Use semantic prefixes matching conventional commits:

```text
feat(scope): short description    # New feature
fix(scope): short description     # Bug fix
docs(scope): short description    # Documentation
chore(scope): short description   # Maintenance
refactor(scope): short description # Code refactoring
perf(scope): short description    # Performance improvement
```

## Issue Body Structure

### For Feature Requests

```markdown
## Summary

One paragraph describing the feature and its value.

## Problem

What problem does this solve? What's the current limitation?

## Proposed Solution

Detailed description with:

- Code examples showing desired behavior
- ASCII diagrams or mockups if applicable
- Configuration examples

## Implementation Notes

- Key files to modify
- Dependencies or prerequisites
- Potential challenges

## Benefits

- Bullet points of user/developer benefits
```

### For Bug Reports

```markdown
## Summary

One paragraph describing the bug.

## Problem

What's happening vs what should happen?
Include:

- Steps to reproduce
- Error messages or screenshots
- Environment details if relevant

## Proposed Solution

How to fix it (if known).

## References

- Links to related issues, docs, or resources
```

### Alternative: Acceptance-Criteria Structure

Any issue (feature, bug, chore, docs) may use this structure instead of the
feature or bug templates above. Preserve applicable details from the original
templates: for bugs include reproduction steps, expected vs actual results,
environment, and available error evidence; for features include implementation
notes, dependencies, and risks.

```markdown
## Summary

One paragraph describing the change and its value.

## Problem

What is wrong or missing today? For bugs: steps to reproduce, actual vs expected
results, error output, and environment.

## Proposed Solution

What to change and how. For features: include implementation notes,
dependencies, and risks where applicable.

## Acceptance Criteria

- [ ] Verifiable condition that must hold when the issue is done

## References

- Links to related issues, PRs, docs, or the parent epic
```

## Roadmap Placement

When the repository has a roadmap (an epic, milestone, or parent issue), apply
parent and milestone independently when each fits:

- Link the new issue as a **native sub-issue** of its parent epic. A mention in
  the body or a task-list entry is not a substitute.
- Place the issue in the **right milestone**.
- If either the parent epic or milestone does not fit, apply the one that does
  and record whichever is missing in the issue instead of guessing.

## Labels

Apply appropriate labels based on issue type:

| Issue Type        | Labels                    |
| ----------------- | ------------------------- |
| New feature       | `enhancement`             |
| Bug fix           | `bug`                     |
| Documentation     | `documentation`           |
| Security issue    | `bug`, `security`         |
| CI/CD related     | `ci`                      |
| New tool (lintro) | `enhancement`, `new tool` |

## AI Implementation Prompt

For issues that involve code changes, add a comment with an AI implementation prompt.

**Exception: deferred design proposals.** Research or design-only issues, where
the design is not yet signed off, get **no** `## AI Implementation Prompt`. State
in the issue body that it is a deferred design proposal, and add the prompt only
after the design is signed off.

````markdown
## AI Implementation Prompt

Use this prompt in a new agent session to implement this feature:

\```
[Concise implementation instructions including:]

## Requirements

### 1. [First Component]

- What to create/modify
- Code examples

### 2. [Second Component]

- What to create/modify
- Code examples

## Files to Modify

- `/path/to/file.py` - description of changes

## Tests

- Test requirements (pytest style, NO test classes)
- Use assertpy, fixtures

## Before Submitting

- Run `uv run lintro chk` - must pass
- Run `uv run lintro fmt` - must pass
- Run `uv run pytest` - must pass
  \```
````

## Usage

When asked to create an issue:

1. **Gather requirements** - Ask clarifying questions if needed
2. **Review existing issues** - Check for duplicates with `gh issue list`
3. **Create the issue**:

   ```bash
   gh issue create \
     --title "feat(scope): description" \
     --label "enhancement" \
     --body "$(cat <<'EOF'
   ## Summary
   ...
   EOF
   )"
   ```

4. **Apply roadmap placement** (when the repository has a roadmap — see Roadmap
   Placement):

   ```bash
   # Set milestone (when one fits)
   gh issue edit <issue-number> --milestone "<milestone-title>"

   # Link as a native sub-issue of its parent epic (when one fits)
   SUB_ID=$(gh api repos/<owner>/<repo>/issues/<issue-number> --jq '.id')
   gh api repos/<owner>/<repo>/issues/<parent-number>/sub_issues \
     --method POST -F sub_issue_id="$SUB_ID"
   ```

5. **Add AI prompt comment** (for implementation issues, not deferred design
   proposals):

   ```bash
   gh issue comment <issue-number> --body "$(cat <<'EOF'
   ## AI Implementation Prompt
   ...
   EOF
   )"
   ```

6. **Return the issue URL** to the user

## Backlog Stewardship

Rules for managing an existing backlog, not just creating new issues.

- **Comment before closing.** Every closed issue gets a comment explaining
  _why_ it's closed and linking to whatever supersedes it (issue, PR, or
  commit).
  - Don't: `gh issue close 42` with no comment.
  - Do: `gh issue comment 42 --body "Superseded by #57, merged in a1b2c3d."`
    then `gh issue close 42`.
- **"Done" means merged to `main`.** Work that exists only on a branch is not
  done. Never close an issue because a branch has the fix — reopen or
  repurpose the issue instead until it lands on `main`.
- **Repurpose before minting.** When scope evolves, prefer retargeting an
  existing issue number over closing it and opening a new one — it preserves
  history and discussion.
- **Placeholder convention for duplicates.** For issues that are redundant or
  would only duplicate another: prefer closing with a supersession comment
  (see above) when the issue has useful comments, an implementation prompt,
  **or a useful body** (repro steps, scoped feature spec, acceptance criteria)
  — do not wipe history that other links or workflows may still need. Only
  convert to a `placeholder` (empty body, title `placeholder`, comments
  cleared) when the issue has **no useful body and no useful discussion** to
  preserve and you are explicitly reserving the number for reuse.
- **Never churn the backlog silently.** Announce close/reopen/create/edit
  changes as you make them — the backlog should stay visible, not shift
  underneath readers.
- **Keep content correct.** Issues must carry accurate scope and follow the
  `/issue` format above. When an assessment (audit, review, incident)
  surfaces a real gap — bug, security issue, tech debt — add a spec-formatted,
  labeled issue for it rather than leaving it undocumented.
- **Dependency-update issues/PRs** (Renovate, Dependabot): follow the
  dependency-triage rule in the `stand-general` skill.

## Examples

### Good Issue Titles

- `feat(cli): add watch mode for continuous linting`
- `fix(parser): handle empty input without crashing`
- `docs(readme): add installation instructions for Windows`
- `refactor(core): simplify plugin loading logic`

### Bad Issue Titles

- `Add feature` (no scope, not descriptive)
- `Bug` (not descriptive)
- `Update code` (vague, no scope)
- `Fixed the thing` (past tense, vague)
