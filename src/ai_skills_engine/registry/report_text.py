"""Render consumer- or vendor-supplied text inside one Markdown report line."""

import re

# Characters that open inline Markdown or HTML: emphasis, code, links,
# images, autolinks, raw HTML, entities and strikethrough.
_INLINE = re.compile(r"([\\`*_\[\]<>&~!|])")
# Line breaks and other controls would let text start a heading or a list.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")


def _one_line(text: str) -> str:
    """Replace every control character with a space.

    Args:
        text: Untrusted text.

    Returns:
        Text that cannot end the current Markdown line.
    """
    return _CONTROL.sub(" ", text)


def inline_text(text: str) -> str:
    """Escape text so it renders literally in a Markdown paragraph.

    Args:
        text: Untrusted text such as an exclusion reason.

    Returns:
        One line with every inline Markdown and HTML opener backslash-escaped.
    """
    return _INLINE.sub(r"\\\1", _one_line(text))


def code_span(text: str) -> str:
    """Wrap text in a Markdown code span that it cannot close.

    Args:
        text: Untrusted text such as a vendor path.

    Returns:
        A code span whose fence is longer than any backtick run inside.
    """
    body = _one_line(text)
    fence = "`" * (max(map(len, re.findall("`+", body)), default=0) + 1)
    pad = " " if body.startswith("`") or body.endswith("`") else ""
    return f"{fence}{pad}{body}{pad}{fence}"
