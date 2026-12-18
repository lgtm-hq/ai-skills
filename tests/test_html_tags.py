"""HTML start-tag tokenizer used by the vendor link rule (ADR 0012)."""

import pytest
from assertpy import assert_that

from ai_skills_engine.artifacts.html_tags import (
    ascii_lower,
    decode_attribute,
    srcset_urls,
    tags,
)

LENGTHENING = "\u0130" * 12  # Each "İ" lower-cases to two code points.


def _names(text: str) -> list[tuple[str, int]]:
    """List tag names and offsets.

    Args:
        text: Input.

    Returns:
        ``(name, start)`` pairs.
    """
    return [(tag.name, tag.start) for tag in tags(text)]


def test_raw_text_end_does_not_drift_on_lengthening_characters() -> None:
    """Offsets stay on the original text when lower-casing would lengthen it."""
    text = f'<script>{LENGTHENING}<a href="../in-script"></script><a href="../x">'
    assert_that(_names(text)).is_equal_to([("script", 0), ("a", text.rindex("<a"))])


def test_link_after_script_is_found_and_link_inside_is_not() -> None:
    """The only link outside the script is the one after it."""
    text = f'<script>{LENGTHENING}</script><a href="../x">x</a>'
    found = [tag for tag in tags(text) if tag.name == "a"]
    assert_that(found).is_length(1)
    assert_that(
        text[found[0].attributes[0].start : found[0].attributes[0].end]
    ).is_equal_to("../x")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "<script><a href=1></SCRIPT><a href=2>",
            [("script", 0), ("a", 27)],
            id="upper-case-close",
        ),
        pytest.param(
            "<script><a href=1></scriptx><a href=2></script><a href=3>",
            [("script", 0), ("a", 47)],
            id="longer-name-does-not-close",
        ),
        pytest.param(
            "<style>x</style ><a href=1>",
            [("style", 0), ("a", 17)],
            id="close-followed-by-space",
        ),
    ],
)
def test_raw_text_close_follows_the_tokenizer(
    text: str, expected: list[tuple[str, int]]
) -> None:
    """``</name`` closes a raw-text element only when a delimiter follows."""
    assert_that(_names(text)).is_equal_to(expected)


def test_names_are_lowered_for_ascii_only() -> None:
    """Tag and attribute names lower ASCII only, never changing length."""
    assert_that(ascii_lower("HREF\u212a\u0130")).is_equal_to("href\u212a\u0130")
    tag = next(tags('<A HREF="x">'))
    assert_that(tag.signature()).is_equal_to(("a", ("href",)))


def test_kelvin_sign_name_is_not_an_ascii_tag() -> None:
    """A name whose Unicode lower-case is ASCII is not that ASCII name."""
    text = "<lin\u212a href=1><a href=2>"
    assert_that(_names(text)).is_equal_to([("lin\u212a", 0), ("a", text.index("<a"))])


def test_tag_inside_quoted_attribute_is_text() -> None:
    """``<a`` inside another tag's quoted attribute value is not a tag."""
    assert_that(_names('<div title="<a href=x>">t</div>')).is_equal_to([("div", 0)])


def test_srcset_keeps_commas_inside_urls() -> None:
    """A srcset URL is a run of non-whitespace; trailing commas are stripped."""
    value = "a,b.png 1x, c.png,, d.png (x, y), e.png"
    assert_that([value[start:end] for start, end in srcset_urls(value)]).is_equal_to(
        ["a,b.png", "c.png", "d.png", "e.png"]
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "<script><!--<script></script><a href=1>--></script><a href=2>",
            [("script", 0), ("a", 51)],
            id="double-escaped-script",
        ),
        pytest.param(
            "<script><!--</script><a href=1>",
            [("script", 0), ("a", 21)],
            id="escaped-script-closes",
        ),
        pytest.param(
            "<script><!--></script><a href=1>",
            [("script", 0), ("a", 22)],
            id="empty-escape",
        ),
        pytest.param("<!--><a href=1>", [("a", 5)], id="empty-comment"),
        pytest.param("<!---><a href=1>", [("a", 6)], id="empty-comment-dash"),
        pytest.param("<!-- x --!><a href=1>", [("a", 11)], id="bang-comment-end"),
        pytest.param(
            "<noscript><a href=1></noscript>",
            [("noscript", 0), ("a", 10)],
            id="noscript-is-markup",
        ),
    ],
)
def test_comments_and_script_states_follow_the_tokenizer(
    text: str, expected: list[tuple[str, int]]
) -> None:
    """Comments end and script escape states as the HTML tokenizer has them."""
    assert_that(_names(text)).is_equal_to(expected)


@pytest.mark.parametrize(
    ("raw", "decoded"),
    [
        pytest.param("?a=1&section=2", "?a=1&section=2", id="legacy-before-alnum"),
        pytest.param("&region=", "&region=", id="legacy-before-equals"),
        pytest.param("&copy=", "&copy=", id="copy-before-equals"),
        pytest.param("&lt=3", "&lt=3", id="lt-before-equals"),
        pytest.param("a&copy b", "a\u00a9 b", id="legacy-before-space"),
        pytest.param("&amp;x&#61;&#x3D;", "&x==", id="terminated-and-numeric"),
        pytest.param("&nosuch;", "&nosuch;", id="unknown-name"),
        pytest.param("?a=1&section;b", "?a=1&section;b", id="longest-match-legacy"),
        pytest.param("&sect;x", "\u00a7x", id="terminated-name"),
    ],
)
def test_attribute_values_decode_like_browsers(raw: str, decoded: str) -> None:
    """Named references without ``;`` stay raw before ``=`` or alphanumerics."""
    assert_that(decode_attribute(raw)).is_equal_to(decoded)
