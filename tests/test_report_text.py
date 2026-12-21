"""Untrusted text renders literally on one Markdown report line."""

from __future__ import annotations

import re

import pytest
from assertpy import assert_that

from ai_skills_engine.registry.report_text import code_span, inline_text

_JOINER = "\u2060"


@pytest.mark.parametrize(
    "character",
    ["\u202a", "\u202b", "\u202c", "\u202d", "\u202e"]
    + ["\u2066", "\u2067", "\u2068", "\u2069", "\u200b", "\ufeff"],
)
def test_bidi_and_zero_width_characters_are_dropped(character: str) -> None:
    """Invisible formatting cannot reorder or hide report text."""
    text = f"safe{character}name"

    assert_that(inline_text(text)).is_equal_to("safename")
    assert_that(code_span(text)).is_equal_to("`safename`")


def test_controls_cannot_start_a_new_line() -> None:
    """Line breaks and ANSI escapes become spaces."""
    assert_that(inline_text("a\n# H1\x1b[31m")).is_equal_to("a # H1 \\[31m")
    assert_that(code_span("a`\n## H2")).is_equal_to("``a` ## H2``")


@pytest.mark.parametrize("text", ["", "\u200b", "\ufeff\u202e"])
def test_empty_code_span_is_not_bare_backticks(text: str) -> None:
    """Empty text renders as a code span holding one space."""
    assert_that(code_span(text)).is_equal_to("` `")


def test_pipes_cannot_split_table_cells() -> None:
    """Inline text always escapes pipes; code spans do when asked."""
    assert_that(inline_text("a|b")).is_equal_to("a\\|b")
    assert_that(code_span("a|b", table=True)).is_equal_to("`a\\|b`")
    assert_that(code_span("a|b")).is_equal_to("`a|b`")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "see https://evil.test/x", "see https\\://evil.test/x", id="scheme"
        ),
        pytest.param("go www.evil.test", "go www\\.evil.test", id="www"),
        pytest.param("WWW.evil.test", "WWW\\.evil.test", id="www-upper"),
        pytest.param("a@b.test", f"a@{_JOINER}b.test", id="email"),
    ],
)
def test_bare_urls_are_not_autolinked(text: str, expected: str) -> None:
    """GFM autolink triggers are escaped."""
    assert_that(inline_text(text)).is_equal_to(expected)


def test_math_is_not_rendered() -> None:
    """Dollar signs are escaped so $x$ is not math."""
    assert_that(inline_text("costs $5, $x$")).is_equal_to("costs \\$5, \\$x\\$")


def test_issue_references_and_mentions_are_not_linked() -> None:
    """A word joiner after # or @ stops GitHub linking or notifying."""
    assert_that(inline_text("fixes #123 for @octocat")).is_equal_to(
        f"fixes #{_JOINER}123 for @{_JOINER}octocat"
    )
    assert_that(inline_text("a # b")).is_equal_to("a # b")


def test_ordinary_text_is_unchanged() -> None:
    """Words, paths and identifiers keep their bytes."""
    assert_that(inline_text("plugins/tool hooks.json SessionStart")).is_equal_to(
        "plugins/tool hooks.json SessionStart"
    )
    assert_that(code_span("plugins/tool/.mcp.json")).is_equal_to(
        "`plugins/tool/.mcp.json`"
    )


@pytest.mark.parametrize(
    "character",
    ["\u200c", "\u200d", "\u200e", "\u200f", "\u061c", "\u00ad"],
    ids=["zwnj", "zwj", "lrm", "rlm", "alm", "soft-hyphen"],
)
def test_joiners_direction_marks_and_soft_hyphens_are_dropped(character: str) -> None:
    """Zero-width joiners, direction marks and soft hyphens cannot hide text."""
    text = f"safe{character}name"

    assert_that(inline_text(text)).is_equal_to("safename")
    assert_that(code_span(text)).is_equal_to("`safename`")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("a|b", "`a\\|b`", id="bare"),
        pytest.param("a\\|b", "`a\\\\\\|b`", id="after-one-backslash"),
        pytest.param("a\\\\|b", "`a\\\\\\|b`", id="after-two-backslashes"),
        pytest.param("a\\\\\\|b", "`a\\\\\\\\\\|b`", id="after-three-backslashes"),
    ],
)
def test_table_pipes_follow_an_odd_backslash_run(text: str, expected: str) -> None:
    """A pipe after backslashes stays escaped under the GFM table rules."""
    rendered = code_span(text, table=True)

    assert_that(rendered).is_equal_to(expected)
    for run in re.findall(r"(\\*)\|", rendered):
        assert_that(len(run) % 2).is_equal_to(1)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("docs/a#b.md", "docs/a#b.md", id="hash-in-path"),
        pytest.param("see a#1", "see a#1", id="hash-in-token"),
        pytest.param("pkg/@scope/x", "pkg/@scope/x", id="at-in-path"),
        pytest.param("x.@y", "x.@y", id="at-after-dot"),
        pytest.param("(#12)", f"(#{_JOINER}12)", id="hash-after-paren"),
        pytest.param("@octocat hi", f"@{_JOINER}octocat hi", id="mention-at-start"),
    ],
)
def test_references_are_neutralised_only_at_word_starts(
    text: str, expected: str
) -> None:
    """``#`` and ``@`` inside a path or token keep their bytes."""
    assert_that(inline_text(text)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("fixes GH-123", f"fixes GH{_JOINER}-123", id="upper"),
        pytest.param("gh-7 again", f"gh{_JOINER}-7 again", id="lower"),
        pytest.param("(GH-9)", f"(GH{_JOINER}-9)", id="after-paren"),
        pytest.param("XGH-1", "XGH-1", id="inside-token"),
        pytest.param("GH-pages", "GH-pages", id="not-a-number"),
    ],
)
def test_gh_issue_references_are_not_linked(text: str, expected: str) -> None:
    """``GH-123`` gets a word joiner, like ``#123``."""
    assert_that(inline_text(text)).is_equal_to(expected)
