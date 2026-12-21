"""Render consumer- or vendor-supplied text inside one Markdown report line."""

import re

# Characters that open inline Markdown or HTML: emphasis, code, links,
# images, autolinks, raw HTML, entities, strikethrough, table cells and math.
_INLINE = re.compile(r"([\\`*_\[\]<>&~!|$])")
# Line breaks and other controls would let text start a heading or a list.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")
# Bidirectional marks and overrides, zero-width characters and the soft
# hyphen can disguise text.
_INVISIBLE = re.compile("[\u00ad\u061c\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")
# GFM turns "scheme://" and "www." into links; escaping the trigger
# punctuation keeps the text literal.
_SCHEME = re.compile(r"(?<=[A-Za-z0-9]):(?=//)")
_WWW = re.compile(r"(?<![\w.])([Ww]{3})\.")
# GitHub links "#123", "@name" and "GH-123" even after Markdown escapes, but
# only where a word starts: never inside a path or token such as
# "docs/a#b.md". A word joiner after the trigger keeps the text readable and
# unlinked.
_WORD_START = r"(?<![\w/.+-])"
_REFERENCE = re.compile(_WORD_START + r"([#@])(?=\w)")
_GH_REFERENCE = re.compile(_WORD_START + r"([Gg][Hh])(?=-\d)")
# GFM also links a bare e-mail address, wherever its "@" sits.
_EMAIL = re.compile(r"(?<=[\w.+-])(@)(?=[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_WORD_JOINER = "\u2060"
# A run of backslashes directly before "|", which a table cell must escape.
_TABLE_PIPE = re.compile(r"(\\*)\|")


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
    for pattern in (_REFERENCE, _GH_REFERENCE, _EMAIL):
        escaped = pattern.sub(r"\1" + _WORD_JOINER, escaped)
    return escaped


def _escape_table_pipe(match: re.Match[str]) -> str:
    """Leave an odd run of backslashes before a ``|`` in a table cell.

    GFM reads ``\\|`` inside a cell as an escaped pipe, but a reader that
    pairs backslashes would see ``\\\\|`` as a literal backslash and a bare
    pipe that ends the cell. One backslash after an even run, or two after an
    odd run, makes the run odd, so every reading keeps the pipe in the cell.

    Args:
        match: Backslash run and the ``|`` after it.

    Returns:
        The run, padded to odd length, and the pipe.
    """
    run = match.group(1)
    return run + "\\" * (1 + len(run) % 2) + "|"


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
        body = _TABLE_PIPE.sub(_escape_table_pipe, body)
    if not body:
        return "` `"
    fence = "`" * (max(map(len, re.findall("`+", body)), default=0) + 1)
    pad = " " if body.startswith("`") or body.endswith("`") else ""
    return f"{fence}{pad}{body}{pad}{fence}"
