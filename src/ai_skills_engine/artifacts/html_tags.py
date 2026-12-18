"""Tokenize HTML start tags with attribute offsets, following the HTML tokenizer.

Only what the link rule needs: start tags, their attributes and the exact
spans of attribute values. Comments, declarations, processing instructions,
end tags and raw-text elements are consumed whole, so text inside a quoted
attribute value, a comment or a ``<script>`` is never read as a tag. A tag
cut off by the end of the input is not a tag.
"""

from __future__ import annotations

import html
import re
import string
from collections.abc import Iterator
from dataclasses import dataclass
from html.entities import html5

_WHITESPACE = " \t\n\r\f"
# HTML lower-cases ASCII letters only. str.lower() follows Unicode, can change
# a string's length (U+0130 becomes two code points) and maps some non-ASCII
# letters to ASCII (U+212A KELVIN SIGN becomes "k").
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
# Raw-text elements as rendered without scripting (GitHub, most viewers), so
# <noscript> content is ordinary markup. <script> has its own escape states.
RAW_TEXT = frozenset(
    {
        "script",
        "style",
        "textarea",
        "title",
        "xmp",
        "iframe",
        "noembed",
        "noframes",
        "plaintext",
    }
)


@dataclass(frozen=True)
class Attribute:
    """One attribute of a start tag.

    Attributes:
        name: Lower-cased attribute name.
        start: Offset of the value (inside any quotes), or of the name when
            there is no value.
        end: Offset just after the value.
        quote: ``"`` or ``'`` for a quoted value, empty for an unquoted value,
            None when the attribute has no value.
    """

    name: str
    start: int
    end: int
    quote: str | None

    def value(self, text: str) -> str:
        """Return the entity-decoded value.

        Args:
            text: The tokenized text.

        Returns:
            Decoded value, empty when the attribute has none.
        """
        return (
            "" if self.quote is None else decode_attribute(text[self.start : self.end])
        )


@dataclass(frozen=True)
class Tag:
    """One start tag.

    Attributes:
        name: Lower-cased tag name.
        start: Offset of ``<``.
        end: Offset just after ``>``.
        attributes: Attributes in source order.
    """

    name: str
    start: int
    end: int
    attributes: tuple[Attribute, ...]

    def signature(self) -> tuple[str, tuple[str, ...]]:
        """Describe the tag without values.

        Returns:
            Tag name and attribute names in source order.
        """
        return self.name, tuple(item.name for item in self.attributes)


_REFERENCE = re.compile(r"&(?:#[xX][0-9a-fA-F]+;?|#[0-9]+;?|[A-Za-z][A-Za-z0-9]*;?)")


def _decode_reference(match: re.Match[str]) -> str:
    """Decode one character reference the way an attribute value does.

    A named reference without a semicolon is left alone when the character
    after the longest legacy name is ``=`` or ASCII alphanumeric, so
    ``&section=2`` stays as written instead of becoming ``§ion=2``.

    Args:
        match: One reference candidate.

    Returns:
        Decoded text for the matched span.
    """
    source = match[0]
    if source.startswith("&#"):
        return html.unescape(source)
    terminated = source.endswith(";")
    name = source[1:-1] if terminated else source[1:]
    if terminated and name + ";" in html5:
        return html5[name + ";"]
    # Longest legacy name (no semicolon), then the attribute-mode exception.
    rest = name + (";" if terminated else "")
    for length in range(len(name), 0, -1):
        if name[:length] in html5:
            following = (
                rest[length : length + 1] or match.string[match.end() : match.end() + 1]
            )
            if following == "=" or (following.isascii() and following.isalnum()):
                return source
            return html5[name[:length]] + rest[length:]
    return source


def decode_attribute(value: str) -> str:
    """Decode character references in an attribute value as browsers do.

    Args:
        value: Raw attribute value.

    Returns:
        Decoded value; legacy names before ``=`` or an alphanumeric stay raw.
    """
    return _REFERENCE.sub(_decode_reference, value)


def ascii_lower(text: str) -> str:
    """Lower-case ASCII letters only, as the HTML tokenizer does.

    Args:
        text: Tag or attribute name.

    Returns:
        The name with ``A``-``Z`` lowered; every other character unchanged,
        so the length never changes.
    """
    return text.translate(_ASCII_LOWER)


def _closing(name: str) -> str:
    """Pattern for an appropriate end tag, ASCII case-insensitive.

    Args:
        name: Lower-case element name.

    Returns:
        Regular expression source matching ``</name`` before a delimiter.
    """
    return "</" + re.escape(name) + r"(?=[ \t\n\r\f/>])"


def raw_text_end(text: str, name: str, index: int) -> int:
    """Find where a raw-text element's content ends, on the original text.

    The search is case-insensitive for ASCII only and runs on ``text``
    itself, so the returned offset is always an offset into ``text``. Like
    the HTML tokenizer, ``</name`` closes the element only when whitespace,
    ``/`` or ``>`` follows. ``<script>`` follows the tokenizer's escaped and
    double-escaped states, so ``<!--<script></script>-->`` does not end it.

    Args:
        text: Input.
        name: Lower-case raw-text element name.
        index: Offset just after the start tag.

    Returns:
        Offset of the closing ``</name``, or the end of the input.
    """
    flags = re.IGNORECASE | re.ASCII
    if name != "script":
        match = re.compile(_closing(name), flags).search(text, index)
        return len(text) if match is None else match.start()
    data = re.compile("<!--|" + _closing("script"), flags)
    escaped = re.compile(
        "-->|" + _closing("script") + r"|<script(?=[ \t\n\r\f/>])", flags
    )
    double = re.compile("-->|" + _closing("script"), flags)
    state = "data"
    while True:
        if state == "data":
            match = data.search(text, index)
            if match is None:
                return len(text)
            if match[0].startswith("</"):
                return match.start()
            # "<!-->" and "<!--->" end the escape at once: let the dashes count.
            state, index = "escaped", match.end() - 2
        elif state == "escaped":
            match = escaped.search(text, index)
            if match is None:
                return len(text)
            if match[0] == "-->":
                state, index = "data", match.end()
            elif match[0].startswith("</"):
                return match.start()
            else:
                state, index = "double", match.end()
        else:
            match = double.search(text, index)
            if match is None:
                return len(text)
            state = "data" if match[0] == "-->" else "escaped"
            index = match.end()


def _comment_end(text: str, index: int) -> int:
    """Find the end of a comment starting at ``index`` as the tokenizer does.

    ``<!-->`` and ``<!--->`` are complete (empty) comments; otherwise the
    comment ends at ``-->`` or ``--!>``.

    Args:
        text: Input.
        index: Offset of ``<!--``.

    Returns:
        Offset just after the comment, or the end of the input.
    """
    if text.startswith("<!-->", index):
        return index + 5
    if text.startswith("<!--->", index):
        return index + 6
    ends = [
        found + len(marker)
        for marker in ("-->", "--!>")
        if (found := text.find(marker, index + 4)) >= 0
    ]
    return min(ends, default=len(text))


def _skip_whitespace(text: str, index: int) -> int:
    """Advance past HTML whitespace.

    Args:
        text: Input.
        index: Current offset.

    Returns:
        First offset that is not whitespace.
    """
    while index < len(text) and text[index] in _WHITESPACE:
        index += 1
    return index


def _attributes(text: str, index: int) -> tuple[list[Attribute], int] | None:
    """Read attributes up to the end of a tag.

    Args:
        text: Input.
        index: Offset just after the tag name.

    Returns:
        Attributes and the offset after ``>``, or None at end of input.
    """
    attributes: list[Attribute] = []
    while True:
        index = _skip_whitespace(text, index)
        if index >= len(text):
            return None
        if text[index] == ">":
            return attributes, index + 1
        if text[index] == "/":
            index += 1
            continue
        start = index
        index += 1  # The first character, even "=", belongs to the name.
        while index < len(text) and text[index] not in _WHITESPACE + "/>=":
            index += 1
        name = ascii_lower(text[start:index])
        after = _skip_whitespace(text, index)
        if after >= len(text):
            return None
        if text[after] != "=":
            attributes.append(Attribute(name=name, start=start, end=index, quote=None))
            continue
        index = _skip_whitespace(text, after + 1)
        if index >= len(text):
            return None
        quote = text[index]
        if quote in "\"'":
            close = text.find(quote, index + 1)
            if close < 0:
                return None
            attributes.append(
                Attribute(name=name, start=index + 1, end=close, quote=quote)
            )
            index = close + 1
        elif quote == ">":
            attributes.append(Attribute(name=name, start=index, end=index, quote=""))
        else:
            start = index
            while index < len(text) and text[index] not in _WHITESPACE + ">":
                index += 1
            attributes.append(Attribute(name=name, start=start, end=index, quote=""))


@dataclass(frozen=True)
class RawText:
    """Content of a raw-text element (script, style, textarea, title, ...).

    Attributes:
        name: Lower-case element name.
        start: Offset just after the start tag.
        end: Offset of the end tag, or the end of the input.
        closed: Whether the end tag was found.
    """

    name: str
    start: int
    end: int
    closed: bool


@dataclass(frozen=True)
class Scan:
    """Everything one tokenizer pass reports.

    Attributes:
        tags: Start tags outside raw text, in document order.
        raw: Raw-text element contents, in document order.
        foreign: SVG/MathML nesting depth at the end of the input.
    """

    tags: tuple[Tag, ...]
    raw: tuple[RawText, ...]
    foreign: int


_FOREIGN = frozenset({"svg", "math"})


def scan(text: str, foreign: int = 0) -> Scan:
    """Tokenize ``text`` into start tags and raw-text contents.

    Inside SVG or MathML (foreign content) a ``<title>``, ``<style>`` or
    ``<script>`` does not switch the tokenizer to raw text.

    Args:
        text: HTML (or Markdown containing HTML).
        foreign: SVG/MathML depth already open before ``text``.

    Returns:
        Start tags, raw-text ranges and the depth at the end.
    """
    found: list[Tag] = []
    raw: list[RawText] = []
    index = 0
    while (index := text.find("<", index)) >= 0:
        if text.startswith("<!--", index):
            index = _comment_end(text, index)
            continue
        following = text[index + 1 : index + 2]
        if following in {"!", "?"}:
            close = text.find(">", index)
            index = len(text) if close < 0 else close + 1
            continue
        closing = following == "/"
        name_start = index + (2 if closing else 1)
        if (
            name_start >= len(text)
            or not text[name_start].isascii()
            or not text[name_start].isalpha()
        ):
            index += 1
            continue
        name_end = name_start
        while name_end < len(text) and text[name_end] not in _WHITESPACE + "/>":
            name_end += 1
        parsed = _attributes(text, name_end)
        if parsed is None:
            break
        attributes, end = parsed
        name = ascii_lower(text[name_start:name_end])
        tag_start, index = index, end
        if closing:
            if name in _FOREIGN and foreign:
                foreign -= 1
            continue
        found.append(
            Tag(name=name, start=tag_start, end=end, attributes=tuple(attributes))
        )
        if name in _FOREIGN and not text[tag_start:end].endswith("/>"):
            foreign += 1
        elif name in RAW_TEXT and not foreign:
            close = raw_text_end(text, name, end)
            raw.append(
                RawText(name=name, start=end, end=close, closed=close < len(text))
            )
            index = close
    return Scan(tags=tuple(found), raw=tuple(raw), foreign=foreign)


def tags(text: str) -> Iterator[Tag]:
    """Yield the start tags an HTML tokenizer would produce for ``text``.

    Args:
        text: HTML (or Markdown containing HTML).

    Yields:
        Start tags in document order.
    """
    yield from scan(text).tags


def srcset_urls(value: str) -> Iterator[tuple[int, int]]:
    """Split a ``srcset`` value into URL spans as the HTML standard does.

    A URL is a run of non-whitespace characters, so commas inside it are
    kept; trailing commas are stripped. Descriptors run to the next comma
    outside parentheses.

    Args:
        value: Raw attribute value.

    Yields:
        ``(start, end)`` offsets of each URL in ``value``.
    """
    index = 0
    while True:
        while index < len(value) and (
            value[index] in _WHITESPACE or value[index] == ","
        ):
            index += 1
        if index >= len(value):
            return
        start = index
        while index < len(value) and value[index] not in _WHITESPACE:
            index += 1
        end = index
        if value[end - 1] == ",":
            while end > start and value[end - 1] == ",":
                end -= 1
            if end > start:
                yield start, end
            continue
        yield start, end
        depth = 0
        while index < len(value):
            character = value[index]
            index += 1
            if character == "(":
                depth += 1
            elif character == ")":
                depth = max(depth - 1, 0)
            elif character == "," and depth == 0:
                break
