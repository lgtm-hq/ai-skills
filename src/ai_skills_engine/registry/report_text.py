"""Render consumer- or vendor-supplied text inside one Markdown report line."""

import re

# Characters that open inline Markdown or HTML: emphasis, code, links,
# images, autolinks, raw HTML, entities, strikethrough, table cells and math.
_INLINE = re.compile(r"([\\`*_\[\]<>&~!|$])")
# Line breaks and other controls would let text start a heading or a list.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")
# Bidirectional overrides and zero-width characters can disguise text.
_INVISIBLE = re.compile("[\u200b\u202a-\u202e\u2066-\u2069\ufeff]")
# GFM turns "scheme://" and "www." into links; escaping the trigger
# punctuation keeps the text literal.
_SCHEME = re.compile(r"(?<=[A-Za-z0-9]):(?=//)")
_WWW = re.compile(r"(?<![\w.])([Ww]{3})\.")
# GitHub links "#123" and "@name" even after Markdown escapes; a word joiner
# after the sigil keeps the text readable and unlinked. It also breaks
# e-mail autolinks.
_REFERENCE = re.compile(r"([#@])(?=\w)")
_WORD_JOINER = "\u2060"


def _one_line(text: str) -> str:
    """Replace controls with a space and drop invisible formatting characters.

    Args:
        text: Untrusted text.

    Returns:
        Text that cannot end the current Markdown line or hide its order.
    """
    return _INVISIBLE.sub("", _CONTROL.sub(" ", text))


def inline_text(text: str) -> str:
    """Escape text so it renders literally in a Markdown paragraph.

    Args:
        text: Untrusted text such as an exclusion reason.

    Returns:
        One line with every inline Markdown and HTML opener backslash-escaped,
        and no autolinks, math, issue references or mentions.
    """
    escaped = _INLINE.sub(r"\\\1", _one_line(text))
    escaped = _WWW.sub(r"\1\\.", _SCHEME.sub(r"\\:", escaped))
    return _REFERENCE.sub(r"\1" + _WORD_JOINER, escaped)


def code_span(text: str, *, table: bool = False) -> str:
    """Wrap text in a Markdown code span that it cannot close.

    Args:
        text: Untrusted text such as a vendor path.
        table: Escape ``|`` so the span cannot end a table cell.

    Returns:
        A code span whose fence is longer than any backtick run inside. Empty
        text renders as a code span holding one space.
    """
    body = _one_line(text)
    if table:
        body = body.replace("|", "\\|")
    if not body:
        return "` `"
    fence = "`" * (max(map(len, re.findall("`+", body)), default=0) + 1)
    pad = " " if body.startswith("`") or body.endswith("`") else ""
    return f"{fence}{pad}{body}{pad}{fence}"
