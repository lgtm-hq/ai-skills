"""Rewrite proven CommonMark destinations and explicitly declared scalar paths."""

import html as html_text
import json
import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from markdown_it.helpers import parseLinkDestination
from markdown_it.token import Token
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from ai_skills_engine.artifacts import html_tags
from ai_skills_engine.artifacts.html_tags import Attribute, Tag
from ai_skills_engine.registry.safe_tree import (
    _COMMONMARK,
    _local_markdown_path,
    check_vendor_link,
    contained_path,
    iter_markdown_destinations,
    walk_files,
)

_CANDIDATES = re.compile(r"\]\(|\]:")
# Line prefixes a destination may continue after: indentation and blockquote
# markers, including blockquotes nested in list items.
_CONTAINER = re.compile(r"[ \t]*(?:>[ \t]?)*[ \t]*")
# Link and image attributes of ADR 0012 section 3, by tag.
_HTML_LINKS = {"a": frozenset({"href"}), "img": frozenset({"src", "srcset"})}
_UNQUOTED_UNSAFE = re.compile(r"""[\s"'=<>`]""")
_HTML_TOKENS = frozenset({"html_inline", "html_block"})
_CODE_TOKENS = frozenset({"fence", "code_block", "code_inline"})
# Parses the positional proof may spend on one file before it gives up and
# reports the remaining candidates as unrewritable.
PROOF_PARSES = 64
_RELATIVE = re.compile(r"""(?<![\w/])(?:\.\.?/)+[^\s<>"'`\[\](){}]+""")


def resource_path(raw: str) -> str | None:
    """Retain literal filesystem spelling in an explicitly declared scalar.

    Percent escapes, query and fragment characters are ordinary filename bytes.
    URL operands retain the existing remote/unsafe scheme policy: a value that
    starts with ``letters:`` or ``//`` is read as a URL, so remote URLs stay
    unchanged and other schemes are rejected. Spell a colon-bearing relative
    filename with a leading ``./`` (``./notes:v1.md``).

    Args:
        raw: Parsed JSON/YAML/frontmatter scalar.

    Returns:
        Unmodified local operand, or None for empty/remote operands.

    Raises:
        ValueError: For unsafe schemes, backslashes or NUL bytes.
    """
    if "\\" in raw or "\0" in raw:
        raise ValueError(f"Unsafe resource path: {raw}")
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", raw) or raw.startswith("//"):
        # Share scheme validation only; filesystem strings never pass its decoder.
        _local_markdown_path(raw_target=raw)
        return None
    return raw or None


def validate_artifact_references(
    *, root: Path, left: frozenset[tuple[str, str]] = frozenset()
) -> None:
    """Validate emitted artifact links to existing files or directories.

    Args:
        root: Isolated capability output tree, including its resource copies.
        left: ``(file, destination)`` pairs of vendor Markdown that ADR 0012
            leaves as upstream wrote them (dead links and host variables).

    Raises:
        ValueError: For missing, unsafe or escaping local targets.
    """
    for path in walk_files(root=root):
        if path.suffix.lower() not in {".md", ".markdown", ".mdc"}:
            continue
        relative = path.relative_to(root).as_posix()
        for raw in iter_markdown_destinations(text=path.read_text(encoding="utf-8")):
            if (relative, raw) in left:
                check_vendor_link(raw)
                continue
            local = _local_markdown_path(raw_target=raw)
            if local is None:
                continue
            target = contained_path(path=path.parent / local, root=root)
            if not target.is_file() and not target.is_dir():
                raise ValueError(f"internal reference missing: {raw}")


def markdown_body(text: str) -> tuple[str, str]:
    """Separate frontmatter while preserving the original source bytes.

    Args:
        text: Original UTF-8 text.

    Returns:
        Unmodified prefix and Markdown body.
    """
    match = re.match(r"\A---\r?\n.*?\r?\n---(?:\r?\n|\Z)", text, flags=re.DOTALL)
    return (text[: match.end()], text[match.end() :]) if match else ("", text)


@dataclass(frozen=True)
class Destination:
    """One proven link or image destination in a Markdown body.

    Attributes:
        start: Offset of the destination span in the body.
        end: Offset just after the span.
        value: Parser-normalized Markdown destination, or the entity-decoded
            HTML attribute value (one ``srcset`` URL each).
        html: Whether the span is in an ``<a href>`` or ``<img src|srcset>``.
        image: Whether the destination is used as an image source.
        uses: How often the parser reports it (a reference definition counts
            once per use); zero for HTML.
        quoted: Whether an HTML value sits inside quotes.
        tag: Source text of the HTML tag containing the value.
        tag_value: ``(start, end)`` of the value within ``tag``.
    """

    start: int
    end: int
    value: str
    html: bool
    image: bool
    uses: int = 0
    quoted: bool = True
    tag: str = ""
    tag_value: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class _Candidate:
    """A span that may be a destination, before the proof.

    Attributes:
        start: Span start in the body.
        end: Span end in the body.
        value: Normalized Markdown destination or decoded HTML value.
        html: Whether the span is an HTML attribute value.
        image: Whether an HTML candidate is an image source.
        quoted: Whether an HTML value sits inside quotes.
        tag: Source text of the containing HTML tag.
        tag_value: ``(start, end)`` of the value within ``tag``.
    """

    start: int
    end: int
    value: str
    html: bool
    image: bool = False
    quoted: bool = True
    tag: str = ""
    tag_value: tuple[int, int] = (0, 0)


def _destination_start(body: str, start: int) -> int:
    """Skip spaces, one line ending and a container prefix before a destination.

    CommonMark allows at most one line ending between ``](`` or ``]:`` and the
    destination; inside a blockquote or list item the next line starts with
    ``>`` markers or indentation. A blank line ends the search, so prose
    followed by a fenced block is never read as a destination.

    Args:
        body: Markdown body.
        start: Offset just after ``](`` or ``]:``.

    Returns:
        Offset of the destination's first character, or of the line ending
        that stops it.
    """
    crossed = False
    while start < len(body):
        if body[start] in " \t\r":
            start += 1
        elif body[start] == "\n" and not crossed:
            crossed = True
            prefix = _CONTAINER.match(body, start + 1)
            start = prefix.end() if prefix else start + 1
        else:
            break
    return start


def _link_attributes(
    text: str, found: Iterable[Tag] | None = None
) -> Iterator[tuple[Tag, Attribute, int, int]]:
    """Yield link and image attribute values of real ``<a>``/``<img>`` tags.

    Tags come from an HTML tokenizer, so text inside another tag's quoted
    attribute value, a comment or a raw-text element is never read.

    Args:
        text: Text to tokenize.
        found: Tags already tokenized from ``text``.

    Yields:
        Tag, attribute and the ``(start, end)`` span of one URL (each
        ``srcset`` URL separately).
    """
    for tag in html_tags.tags(text) if found is None else found:
        wanted = _HTML_LINKS.get(tag.name)
        if wanted is None:
            continue
        for attribute in tag.attributes:
            if attribute.quote is None or attribute.name not in wanted:
                continue
            if attribute.name == "srcset":
                raw = text[attribute.start : attribute.end]
                for start, end in html_tags.srcset_urls(raw):
                    yield tag, attribute, attribute.start + start, attribute.start + end
            elif attribute.end > attribute.start:
                yield tag, attribute, attribute.start, attribute.end


def _line_mapper(
    content: str, lines: Sequence[str], starts: Sequence[int], first: int
) -> Callable[[int], int | None]:
    """Map offsets in a token's content back to the body.

    CommonMark strips container prefixes and indentation from the lines of a
    block, so each content line is matched as a suffix of its body line.

    Args:
        content: Token content.
        lines: Body lines without line endings.
        starts: Body offset of each line.
        first: Body line of the content's first line.

    Returns:
        Content offset to body offset, or None when a line cannot be matched.
    """
    content_lines = content.split("\n")
    content_starts, offset = [], 0
    bases: list[int | None] = []
    for number, line in enumerate(content_lines):
        content_starts.append(offset)
        offset += len(line) + 1
        index = first + number
        if index >= len(lines):
            bases.append(None)
            continue
        source = lines[index].rstrip("\r")
        trimmed = source.rstrip()
        if source.endswith(line):
            bases.append(starts[index] + len(source) - len(line))
        elif trimmed.endswith(line):
            bases.append(starts[index] + len(trimmed) - len(line))
        else:
            bases.append(None)

    def mapped(position: int) -> int | None:
        number = bisect_right(content_starts, position) - 1
        base = bases[number]
        return None if base is None else base + position - content_starts[number]

    return mapped


@dataclass(frozen=True)
class _Piece:
    """One HTML token (or inline HTML tag) with its place in the body.

    Attributes:
        text: Token content.
        base: Offset of ``text`` within the token content of ``mapper``.
        mapper: Token content offset to body offset.
        token_end: Body offset where the CommonMark token ends.
    """

    text: str
    base: int
    mapper: Callable[[int], int | None]
    token_end: int


@dataclass(frozen=True)
class _HtmlScan:
    """HTML links of a body, and the ones that are not links.

    Attributes:
        candidates: Link attribute values outside raw text, mapped to the body.
        values: Every link value read from HTML tokens outside raw text.
        skipped: ``(value, cause)`` of link-like values that are not links:
            inside a raw-text element, or a tag CommonMark renders as text.
    """

    candidates: tuple[_Candidate, ...]
    values: Counter[str]
    skipped: tuple[tuple[str, str], ...]


def _pieces(body: str) -> tuple[list[_Piece], list[str]]:
    """Collect HTML tokens and the text runs between inline HTML tags.

    Args:
        body: Markdown body.

    Returns:
        HTML pieces in document order, and inline text runs (prose that may
        look like a tag CommonMark did not accept as HTML).
    """
    lines = body.split("\n")
    starts, offset = [], 0
    for line in lines:
        starts.append(offset)
        offset += len(line) + 1
    pieces: list[_Piece] = []
    texts: list[str] = []
    for token in _COMMONMARK.parse(src=body):
        if token.map is None or token.type not in {"html_block", "inline"}:
            continue
        last = min(token.map[1], len(lines)) - 1
        token_end = starts[last] + len(lines[last])
        mapper = _line_mapper(token.content, lines, starts, token.map[0])
        if token.type == "html_block":
            pieces.append(_Piece(token.content, 0, mapper, token_end))
            continue
        cursor, run = 0, ""
        for child in token.children or ():
            if child.type == "text":
                run += child.content
                continue
            if run:
                texts.append(run)
                run = ""
            if child.type != "html_inline":
                continue
            found = token.content.find(child.content, cursor)
            if found >= 0:
                pieces.append(_Piece(child.content, found, mapper, token_end))
                cursor = found + len(child.content)
        if run:
            texts.append(run)
    return pieces, texts


def _closing(name: str) -> re.Pattern[str]:
    """Match an end tag that closes a raw-text element.

    Args:
        name: Lower-case element name.

    Returns:
        ASCII case-insensitive pattern for ``</name`` before a delimiter.
    """
    return re.compile(
        "</" + re.escape(name) + r"(?=[ \t\n\r\f/>])", re.IGNORECASE | re.ASCII
    )


@lru_cache(maxsize=16)
def _html_scan(body: str) -> _HtmlScan:
    """Read HTML links per CommonMark token, with raw-text ranges on the body.

    Each HTML token is tokenized on its own, so a stray ``<`` in prose or code
    cannot shift the scan, carrying only SVG/MathML nesting forward. A
    ``<script>``, ``<style>``, ``<textarea>`` or ``<title>`` left open by an
    HTML token makes a raw-text range. The range ends at the next matching
    end tag in an HTML token, or else at the end of the opening token, never
    at the end of the file. While it is open, other raw-text start tags open
    nothing. Link-like values inside a range, and tags CommonMark renders as
    text, are reported, never dropped silently.

    Args:
        body: Markdown body.

    Returns:
        Candidates, all link values in HTML and the skipped values.
    """
    pieces, texts = _pieces(body)
    scans, foreign = [], 0
    for piece in pieces:
        result = html_tags.scan(piece.text, foreign)
        foreign = result.foreign
        scans.append(result)

    ranges: list[tuple[int, int, str]] = []

    def inside(position: int) -> str | None:
        return next(
            (name for low, high, name in ranges if low <= position < high), None
        )

    for index, (piece, result) in enumerate(zip(pieces, scans, strict=True)):
        for raw in result.raw:
            if raw.closed:
                continue
            opened = piece.mapper(piece.base + raw.start)
            if opened is None or inside(opened) is not None:
                continue
            close = piece.token_end
            for later in pieces[index + 1 :]:
                match = _closing(raw.name).search(later.text)
                at = None if match is None else later.mapper(later.base + match.start())
                if at is not None:
                    close = at
                    break
            ranges.append((opened, max(close, opened), raw.name))

    candidates: list[_Candidate] = []
    values: Counter[str] = Counter()
    skipped: list[tuple[str, str]] = []
    for piece, result in zip(pieces, scans, strict=True):
        start_at = piece.mapper(piece.base)
        enclosing = None if start_at is None else inside(start_at)
        for raw in result.raw:
            content = piece.text[raw.start : raw.end]
            skipped.extend(
                (html_tags.decode_attribute(value), _raw_cause(raw.name))
                for value in _link_like(content)
            )
        for tag, attribute, low, high in _link_attributes(piece.text, result.tags):
            literal = piece.text[low:high]
            value = html_tags.decode_attribute(literal)
            at = None if "\n" in literal else piece.mapper(piece.base + low)
            element = enclosing if at is None else inside(at)
            if element is not None:
                skipped.append((value, _raw_cause(element)))
                continue
            values[value] += 1
            if at is None or body[at : at + len(literal)] != literal:
                continue
            candidates.append(
                _Candidate(
                    start=at,
                    end=at + len(literal),
                    value=value,
                    html=True,
                    image=tag.name == "img",
                    quoted=attribute.quote != "",
                    tag=piece.text[tag.start : tag.end],
                    tag_value=(low - tag.start, high - tag.start),
                )
            )
    for text in texts:
        skipped.extend(
            (html_tags.decode_attribute(text[low:high]), _TEXT_CAUSE)
            for _tag, _attribute, low, high in _link_attributes(text)
        )
    return _HtmlScan(
        candidates=tuple(candidates), values=values, skipped=tuple(skipped)
    )


_TEXT_CAUSE = "tag is not HTML to CommonMark and renders as text"
# Report-only sweep of raw text: script content is not markup, so comments and
# strings there may hide a link-like tag the tokenizer never reads as a tag.
_LINK_LIKE = re.compile(
    r"""<(?:a|img)\b[^>]*?\b(?:href|src)\s*=\s*"""
    r"""(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<uq>[^\s>"']+))""",
    re.IGNORECASE | re.ASCII,
)


def _link_like(content: str) -> Iterator[str]:
    """Find link-like ``<a href>``/``<img src>`` values in raw text, to report.

    Args:
        content: Raw-text element content.

    Yields:
        Literal attribute values.
    """
    for match in _LINK_LIKE.finditer(content):
        value = match["dq"] if match["dq"] is not None else match["sq"]
        value = match["uq"] if value is None else value
        if value:
            yield value


def _raw_cause(name: str) -> str:
    """Describe why a link-like value inside raw text is not a link.

    Args:
        name: Raw-text element name.

    Returns:
        Report cause.
    """
    return f"inside raw-text element <{name}>"


def skipped_html(body: str) -> tuple[tuple[str, str], ...]:
    """List link-like HTML values that are not links, with the reason.

    Args:
        body: Markdown body without frontmatter.

    Returns:
        ``(value, cause)`` pairs in document order.
    """
    return _html_scan(body).skipped


def _candidates(
    body: str, known: frozenset[str]
) -> tuple[list[_Candidate], Counter[str]]:
    """Locate every span that may be a destination, without proving it.

    A Markdown candidate is kept only when its value is a destination the
    parser reported for the original body, so prose such as ``Example [1]:``
    cannot swallow the text after it.

    Args:
        body: Markdown body.
        known: Destinations parsed from the original body.

    Returns:
        Non-overlapping candidates in document order, and every HTML link
        value outside raw text (to report the ones that are not proven).
    """
    found = []
    for match in _CANDIDATES.finditer(body):
        start = _destination_start(body, match.end())
        parsed = parseLinkDestination(body, start, len(body))
        if not parsed.ok or parsed.pos <= start:
            continue
        value = _COMMONMARK.normalizeLink(parsed.str)
        if value in known:
            found.append(
                _Candidate(start=start, end=parsed.pos, value=value, html=False)
            )
    html = _html_scan(body)
    found.extend(html.candidates)
    kept: list[_Candidate] = []
    for item in sorted(found, key=lambda item: (item.start, item.end)):
        if not kept or item.start >= kept[-1].end:
            kept.append(item)
    return kept, html.values


def _walk(tokens: Sequence[Token]) -> Iterator[Token]:
    """Yield every token, children included.

    Args:
        tokens: Parsed tokens.

    Yields:
        Tokens in document order.
    """
    for token in tokens:
        yield token
        if token.children:
            yield from _walk(token.children)


@dataclass(frozen=True)
class _Parsed:
    """What the proof needs from one CommonMark parse.

    Attributes:
        hrefs: Link, image and reference destinations with the image flag.
        html: Contents of HTML tokens.
        structure: Token types, with the contents of code tokens.
    """

    hrefs: tuple[tuple[str, bool], ...]
    html: tuple[str, ...]
    structure: tuple[tuple[str, str], ...]

    def kinds(self) -> list[str]:
        """List token types only.

        Returns:
            Token types in document order.
        """
        return [kind for kind, _content in self.structure]

    def tags(self) -> list[tuple[str, tuple[str, ...]]]:
        """Describe every HTML start tag by name and attribute names.

        Returns:
            Tag signatures in document order.
        """
        return [
            tag.signature() for content in self.html for tag in html_tags.tags(content)
        ]


def _parse(text: str) -> _Parsed:
    """Parse once and keep destinations, HTML and structure.

    Args:
        text: Markdown body.

    Returns:
        Parse summary.
    """
    env: dict[str, object] = {}
    tokens = list(_walk(_COMMONMARK.parse(src=text, env=env)))
    hrefs = []
    for token in tokens:
        if token.type == "link_open":
            hrefs.append((str(token.attrGet("href") or ""), False))
        elif token.type == "image":
            hrefs.append((str(token.attrGet("src") or ""), True))
    references = env.get("references")
    if isinstance(references, dict):
        hrefs.extend(
            (record["href"], False)
            for record in references.values()
            if isinstance(record, dict) and isinstance(record.get("href"), str)
        )
    return _Parsed(
        hrefs=tuple(hrefs),
        html=tuple(token.content for token in tokens if token.type in _HTML_TOKENS),
        structure=tuple(
            (token.type, token.content if token.type in _CODE_TOKENS else "")
            for token in tokens
        ),
    )


def destinations(body: str) -> tuple[tuple[Destination, ...], Counter[str]]:
    """Prove every link, image and HTML destination of a body.

    Candidate spans are replaced by unique placeholders and the body is
    parsed. A placeholder that comes back as a link, image or reference
    destination, or as a link attribute of a real HTML tag, is a real
    destination; one inside code or prose is not. A substitution must keep
    the token structure and the original destinations exactly. When it does
    not, the candidates are split and proven in halves, so a false candidate
    is tied to its position and excluded on its own (one parse when nothing
    is wrong; a few more per false candidate). The halving stops after
    :data:`PROOF_PARSES` parses; candidates not proven by then are reported.

    Args:
        body: Markdown body without frontmatter.

    Returns:
        Proven destinations in document order, and the values of destinations
        that could not be proven (Markdown or HTML), which are never edited.
    """
    original = _parse(body)
    expected = Counter(href for href, _image in original.hrefs if href)
    candidates, in_html = _candidates(body, frozenset(expected))
    marker = "aisdest"
    while marker in body:
        marker += "x"
    pattern = re.compile(re.escape(marker) + r"(\d{7})")

    def substitute(indices: Sequence[int]) -> _Parsed | None:
        pieces, position = [], 0
        for index in indices:
            candidate = candidates[index]
            pieces.extend([body[position : candidate.start], f"{marker}{index:07d}"])
            position = candidate.end
        pieces.append(body[position:])
        proof = _parse("".join(pieces))
        mapped: Counter[str] = Counter()
        for href, _image in proof.hrefs:
            match = pattern.fullmatch(href)
            if match and not candidates[int(match[1])].html:
                mapped[candidates[int(match[1])].value] += 1
            elif href:
                mapped[href] += 1
        if mapped != expected or proof.kinds() != original.kinds():
            return None
        return proof

    budget = [PROOF_PARSES]

    def prove(indices: Sequence[int]) -> list[int]:
        if not indices:
            return []
        if budget[0] <= 0:
            return []
        budget[0] -= 1
        if substitute(indices) is not None:
            return list(indices)
        if len(indices) == 1:
            return []
        middle = len(indices) // 2
        return prove(indices[:middle]) + prove(indices[middle:])

    safe = prove(range(len(candidates)))
    proof = substitute(safe)
    if proof is None:
        return (), expected + in_html
    markdown: dict[int, tuple[bool, int]] = {}
    for href, image in proof.hrefs:
        match = pattern.fullmatch(href)
        if match and not candidates[int(match[1])].html:
            index = int(match[1])
            seen, uses = markdown.get(index, (False, 0))
            markdown[index] = (seen or image, uses + 1)
    real_html = {
        int(found[1])
        for content in proof.html
        for _tag, _attribute, start, end in _link_attributes(content)
        if (found := pattern.fullmatch(content[start:end]))
    }
    proven = [
        Destination(
            start=candidates[index].start,
            end=candidates[index].end,
            value=candidates[index].value,
            html=False,
            image=image,
            uses=uses,
        )
        for index, (image, uses) in markdown.items()
    ]
    proven.extend(
        Destination(
            start=candidates[index].start,
            end=candidates[index].end,
            value=candidates[index].value,
            html=True,
            image=candidates[index].image,
            quoted=candidates[index].quoted,
            tag=candidates[index].tag,
            tag_value=candidates[index].tag_value,
        )
        for index in real_html
        if candidates[index].html
    )
    # Count per occurrence: a value proven at one position says nothing
    # about another position the proof did not reach.
    located: Counter[str] = Counter()
    for item in proven:
        if not item.html:
            located[item.value] += item.uses
    unproven = expected - located
    unproven.update(in_html - Counter(item.value for item in proven if item.html))
    return tuple(sorted(proven, key=lambda item: item.start)), unproven


def _html_value(destination: Destination, new: str) -> str | None:
    """Write a replacement HTML attribute value without adding any quote.

    The value is entity-escaped, so it carries no quote character. An
    unquoted value that would need quoting is refused: a quote added here
    could close an attribute the rendered document still has open.

    Args:
        destination: Proven HTML destination of a real attribute.
        new: Replacement URL.

    Returns:
        Replacement text for the value span, or None to refuse the edit.
    """
    escaped = html_text.escape(new, quote=True)
    if not destination.quoted and _UNQUOTED_UNSAFE.search(escaped):
        return None
    return escaped


def needs_quotes(destination: Destination, new: str) -> bool:
    """Whether writing ``new`` into this HTML value would need added quotes.

    Args:
        destination: Proven HTML destination.
        new: Replacement URL.

    Returns:
        True for an unquoted value whose replacement needs quoting.
    """
    return _html_value(destination, new) is None


def _tag_keeps_shape(destination: Destination, value: str) -> bool:
    """Check one HTML edit against its own tag before applying it.

    The edited tag must tokenize to exactly one tag with the same name and
    attribute names, spanning the whole edited text.

    Args:
        destination: Proven HTML destination.
        value: Replacement text for its value span.

    Returns:
        Whether the edit leaves the tag's shape intact.
    """
    start, end = destination.tag_value
    edited = destination.tag[:start] + value + destination.tag[end:]
    before = list(html_tags.tags(destination.tag))
    after = list(html_tags.tags(edited))
    return (
        len(before) == len(after) == 1
        and before[0].signature() == after[0].signature()
        and after[0].start == 0
        and after[0].end == len(edited)
    )


def apply_edits(
    *, body: str, edits: Iterable[tuple[Destination, str]]
) -> tuple[str | None, frozenset[Destination]]:
    """Replace destination spans in one pass and verify the result once.

    Markdown destinations are written in angle brackets; HTML attribute values
    are entity-escaped in place and never gain a quote. Each HTML edit must
    first keep its own tag's name and attribute names, or it is refused. The
    edited body is then reparsed once: its token structure and code, its
    Markdown destinations and every HTML tag's name and attribute names must
    be as expected. When that fails with HTML edits, they are all refused and
    the Markdown edits are verified alone.

    Args:
        body: Markdown body the destinations were proven in.
        edits: Proven destinations and their replacements.

    Returns:
        The edited body (None when even the Markdown edits fail) and the
        HTML destinations whose edits were refused.
    """
    ordered = sorted(edits, key=lambda item: item[0].start)
    if not ordered:
        return body, frozenset()
    original = _parse(body)
    planned: list[tuple[Destination, str]] = []
    refused: set[Destination] = set()
    for destination, new in ordered:
        if destination.html:
            value = _html_value(destination, new)
            if value is None or not _tag_keeps_shape(destination, value):
                refused.add(destination)
                continue
            planned.append((destination, value))
        else:
            planned.append((destination, "<" + new + ">"))
    edited = _verified(body=body, original=original, planned=planned, edits=ordered)
    if edited is None and any(item.html for item, _value in planned):
        refused.update(item for item, _value in planned if item.html)
        planned = [(item, value) for item, value in planned if not item.html]
        edited = _verified(body=body, original=original, planned=planned, edits=ordered)
    return edited, frozenset(refused)


def _verified(
    *,
    body: str,
    original: _Parsed,
    planned: Sequence[tuple[Destination, str]],
    edits: Sequence[tuple[Destination, str]],
) -> str | None:
    """Apply planned replacements and verify the edited body once.

    Args:
        body: Original body.
        original: Its parse.
        planned: Destinations and the exact text replacing their spans.
        edits: Destinations and their new URLs, for the expected destinations.

    Returns:
        The edited body, or None when the reparse disagrees.
    """
    if not planned:
        return body
    urls = {destination: new for destination, new in edits}
    expected = Counter(href for href, _image in original.hrefs if href)
    pieces, position = [], 0
    for destination, value in planned:
        if not destination.html:
            expected[destination.value] -= destination.uses
            expected[_COMMONMARK.normalizeLink(urls[destination])] += destination.uses
        pieces.extend([body[position : destination.start], value])
        position = destination.end
    pieces.append(body[position:])
    edited = "".join(pieces)
    result = _parse(edited)
    if (
        result.structure != original.structure
        or Counter(href for href, _image in result.hrefs if href) != +expected
        or result.tags() != original.tags()
    ):
        return None
    return edited


def rewrite_markdown(*, text: str, replace: Callable[[str], str | None]) -> str:
    """Edit Markdown destinations only when a CommonMark reparse proves them.

    A candidate in prose, a fence or a code span cannot pass the proof (see
    :func:`destinations`). Everything outside the destination spans,
    including indentation, titles, prose and code, stays byte-for-byte.

    Args:
        text: Original Markdown.
        replace: Return a relocated destination or None to preserve it.

    Returns:
        Source with only authenticated destination spans changed.
    """
    prefix, body = markdown_body(text)
    proven, _unproven = destinations(body)
    edits = []
    for destination in proven:
        if destination.html:
            continue
        new = replace(destination.value)
        if new is not None and new != destination.value:
            edits.append((destination, new))
    edited, _refused = apply_edits(body=body, edits=edits)
    return prefix + (body if edited is None else edited)


def _pointer(*, node: Node, pointer: str) -> ScalarNode:
    """Locate a declared scalar via a strict JSON pointer in parsed YAML.

    Args:
        node: YAML/JSON document root.
        pointer: RFC 6901 pointer.

    Returns:
        Scalar node with source positions.

    Raises:
        ValueError: If the pointer is invalid, ambiguous, missing or not a scalar.
    """
    if not pointer.startswith("/"):
        raise ValueError("Resource path fields require nonempty JSON pointers")
    current = node
    for encoded in pointer[1:].split("/"):
        if re.search(r"~(?![01])", encoded):
            raise ValueError("Invalid resource path pointer escape")
        part = encoded.replace("~1", "/").replace("~0", "~")
        if isinstance(current, MappingNode):
            matches = [
                value
                for key, value in current.value
                if isinstance(key, ScalarNode) and key.value == part
            ]
            if len(matches) != 1:
                raise ValueError("Missing or ambiguous declared resource path field")
            current = matches[0]
        elif (
            isinstance(current, SequenceNode)
            and part.isdecimal()
            and str(int(part)) == part
            and int(part) < len(current.value)
        ):
            current = current.value[int(part)]
        else:
            raise ValueError("Missing declared resource path field")
    if not isinstance(current, ScalarNode) or current.tag != "tag:yaml.org,2002:str":
        raise ValueError("Declared resource path field must be a string scalar")
    return current


def _quoted(value: str) -> str:
    """Serialize a double-quoted scalar that JSON and YAML both reparse exactly.

    Supplementary characters stay literal: YAML decodes JSON surrogate-pair
    escapes as two lone surrogates. Nonprintable BMP characters, including NEL
    and the Unicode line/paragraph separators, use escapes valid in both.

    Args:
        value: Replacement scalar value.

    Returns:
        Quoted scalar spelling.

    Raises:
        ValueError: If either parser would not return the exact value.
    """
    quoted = "".join(
        (
            f"\\u{ord(character):04x}"
            if ord(character) <= 0xFFFF and not character.isprintable()
            else character
        )
        for character in json.dumps(value, ensure_ascii=False)
    )
    if yaml.safe_load(quoted) != value or json.loads(quoted) != value:
        raise ValueError("Resource path field cannot be serialized exactly")
    return quoted


def rewrite_fields(
    *,
    text: str,
    pointers: tuple[str, ...],
    markdown: bool,
    replace: Callable[[str], str | None],
) -> str:
    """Change declared JSON/YAML/frontmatter scalars without dumping the document.

    Args:
        text: Original UTF-8 source.
        pointers: Explicit consumer/publisher-declared path field locations.
        markdown: Whether pointers address the YAML frontmatter.
        replace: Relocation function for each declared scalar path.

    Returns:
        Source with exact scalar spans replaced, retaining every other byte.

    Raises:
        ValueError: For missing fields, aliases, tags or unsupported scalar syntax.
    """
    prefix, _body = markdown_body(text) if markdown else (text, "")
    offset = prefix.index("\n") + 1 if markdown and prefix else 0
    source = prefix[offset : prefix.rfind("---")] if markdown and prefix else prefix
    if markdown and not prefix:
        raise ValueError("Declared resource path requires YAML frontmatter")
    try:
        tokens = tuple(yaml.scan(source))
        root = yaml.compose(source, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise ValueError("Malformed declared resource path document") from error
    if any(
        isinstance(token, (yaml.AliasToken, yaml.AnchorToken, yaml.TagToken))
        for token in tokens
    ):
        raise ValueError(
            "Resource path fields cannot use YAML aliases, anchors or tags"
        )
    if root is None:
        raise ValueError("Empty resource path document")
    edits = []
    for pointer in pointers:
        node = _pointer(node=root, pointer=pointer)
        if node.style in {"|", ">"}:
            raise ValueError("Resource path fields require ordinary string scalars")
        new = replace(node.value)
        if new is not None and new != node.value:
            edits.append(
                (
                    node.start_mark.index + offset,
                    node.end_mark.index + offset,
                    _quoted(new),
                )
            )
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def opaque_references(*, text: str, replace: Callable[[str], str | None]) -> bool:
    """Detect relative references left in prose/code, never rewrite them.

    Args:
        text: Text after structural rewrites.
        replace: Relocation function for source-coordinate operands.

    Returns:
        Whether a demonstrated path requirement would move or escape.
    """
    if any(
        marker in text
        for marker in (
            "${CLAUDE_PLUGIN_ROOT}",
            "$CLAUDE_PLUGIN_ROOT",
            "${CURSOR_PLUGIN_ROOT}",
        )
    ):
        return True
    return any(
        replace(match.group().rstrip(".,;:")) is not None
        for match in _RELATIVE.finditer(text)
    )
