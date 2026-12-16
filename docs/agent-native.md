# Publishing documentation for agents

An agent should be able to choose a task from one small file and complete it
with one more fetch. The commands must work for the version the reader has.

This standard covers ai-skills, py-lintro and lgtm-ci. The
[ai-skills site implementation in #711](https://github.com/lgtm-hq/ai-skills/issues/711)
tracks the router, adoption packet, mirrors, catalog and post-build checks.
The requirements below also cover future packets and integrations.
Paths are relative to the deployed site root, including its project prefix.

## Publish from one source

At build time, use the same Astro Content Layer entries for HTML, Markdown and
agent files. Read public guides from `docs/**/*.md` and structured facts from
the product's YAML or JSON. Exclude private and internal material before indexing.

For ai-skills, read skill names and triggers from `skills/*/SKILL.md`. Read
package membership and vendor pins from `bundles.yaml` and `vendors.yaml`.
Regenerate those two registries from `ai-skills.yaml`. Never maintain a second
catalog or a separate set of install instructions for agents.

Stamp the router and every packet at the top. Include the same fields in
`/catalog.json`. All files in a build must agree.

| Field            | Value                                                      |
| ---------------- | ---------------------------------------------------------- |
| `schema_version` | Format revision understood by the reader                   |
| `version`        | Product version from the build inputs                      |
| `commit_sha`     | Full Git commit that supplied those inputs                 |
| `channel`        | `released` for a verified tag, otherwise `main-unreleased` |

A main build can carry the last release's version. Check the channel and commit
before recommending a flag. If the installed version differs, fetch its pinned
packet or stop and report the mismatch. Never infer a release from a version alone.

## Route a request

Generate `/llms.txt` as a Markdown index following the llms.txt convention.
Aim for 1,000 tokens and reject more than 2,000, including the header.

- Give the product name, a one-line description and a reason to choose another tool.
- Offer three to five descriptive task links. Link only to published files.
  Use a guide's Markdown mirror until its packet exists.
- Under **Always true**, list at most ten constraints that apply across tasks.
  For example, managed delivery must honor the requested scope or refuse it.
- Under **Do not**, name actions to refuse. Never bypass policy, approve an
  executable for the user or propose an unreleased command for a tagged install.
- Give one verification command and its expected result. For an ai-skills source
  checkout with uv, run `bash scripts/validate.sh`. Expect exit code zero and
  the final line `Validation passed.`

## Complete a task in one fetch

Start with `/llms/adopt.txt`. Apply the same contract to `/llms/configure.txt`,
`/llms/troubleshoot.txt` and `/llms/upgrade.txt`. Aim for 3,000 tokens and reject
more than 15,000 per packet. Replace stale steps before adding new ones.

A packet must work with no router context or follow-up documentation fetch.
State prerequisites and required permissions. Branch on the installed version,
host, scope and network policy. Give exact commands for each supported path,
a verification command with expected output and a recovery step for failure.
Repeat the applicable **Do not** rules from the same source. Test the packet alone.

For example, the adoption packet must distinguish a checkout-based gateway
from a launcher with a signed catalog. If the user needs project scope and
the launcher only writes user files, stop before installation.

## Expose each page and the catalog

Emit exactly one raw `/<route>.md` per public HTML docs route. Preserve the
heading order, prose, code and link destinations. Strip layout, navigation and
JSX. Resolve links from the mirror's URL, including the site prefix.

Advertise the mirror in the HTML head. This example uses the site prefix
for a route named `guide`.

```html
<link rel="alternate" type="text/markdown" href="/ai-skills/guide.md" />
```

Provide a keyboard-accessible **Copy for AI** button and a **View .md** link
without a hydrated island. Keep the link usable without JavaScript. Announce
success or failure with `aria-live="polite"`. Mark the controls
`data-pagefind-ignore` and apply the same AA checks as the rest of the page.

Validate `/catalog.json` against a versioned JSON Schema. Include stable IDs,
source links and the fields agents need to select an action.

| Product   | Catalog entries                                                       |
| --------- | --------------------------------------------------------------------- |
| ai-skills | Packages, skills including ungrouped skills, triggers and vendor pins |
| py-lintro | Tools, configuration keys and CLI flags                               |
| lgtm-ci   | Workflows, inputs and presets                                         |

## Prevent drift in CI

1. Run each source generator in `--check` mode or regenerate and require a
   clean diff. Use `product-snapshot.py` for py-lintro, the catalog and egress
   preset renderers for lgtm-ci, and `bash scripts/validate.sh` for ai-skills.
2. Execute fenced examples marked `test` in disposable repositories. Check CLI
   syntax against help and run the commands. Validate YAML and JSON against
   published schemas, workflows with actionlint and installs against real
   release assets. Fail if a required example was skipped.
3. Map public paths to their guides in `docs/map.yml`. When a PR changes a
   mapped contract, require the mapped docs or a `docs: n/a — <reason>` trailer.
   Leave unmapped internal refactors alone.
4. After the Astro build, run `verify-agent-artifacts.mjs`. Count tokens with
   a pinned tokenizer or documented conservative bound. Fail either budget
   overrun, missing or extra mirrors, incorrect alternates, leaked JSX, invalid
   schemas and inconsistent stamps. Compare IDs and exact counts across source
   data, JSON, router and packet summaries, and HTML. Count each skill once.
   Run Lychee on built links and fragments before deployment.
5. Regenerate versions and SHA pins in the version PR. After tagging, check
   the published assets, rebuild the packets from that commit with
   `channel: released` and rerun the gates before publishing.

Record the local generation command in each repository's `AGENTS.md`. Require
agents to run `docs:gen` or the documented equivalent before committing, update
mapped docs in the same PR and never edit generated output by hand.

## Make the router discoverable

Reserve two README lines for "Using an AI agent?" and the site's router URL.
Keep the planned `adopt-lgtm-ci` and `adopt-lintro` skills thin. Fetch the
version-pinned adoption packet and verify its stamp. Expose the same packets
through `lintro://docs/{task}` in `lintro mcp`. Neither entry point should
carry its own instructions.
