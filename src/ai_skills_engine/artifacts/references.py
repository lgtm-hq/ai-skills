"""Rewrite proven CommonMark destinations and explicitly declared scalar paths."""

import html as html_text
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml
from markdown_it.helpers import parseLinkDestination
from markdown_it.token import Token
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from ai_skills_engine.registry.safe_tree import (
    _COMMONMARK,
    _local_markdown_path,
    contained_path,
    iter_markdown_destinations,
    walk_files,
)

_CANDIDATES = re.compile(r"\]\(|\]:")
# Line prefixes a destination may continue after: indentation and blockquote
# markers, including blockquotes nested in list items.
_CONTAINER = re.compile(r"[ \t]*(?:>[ \t]?)*[ \t]*")
_HTML_TAG = re.compile(r"<(?P<tag>[A-Za-z][A-Za-z0-9-]*)(?=[\s/>])")
_HTML_ATTRIBUTE = re.compile(
    r"""\s*(?P<name>[^\s"'>/=]+)"""
    r"""(?:\s*=\s*(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<uq>[^\s"'=<>`]+)))?"""
)
# Link and image attributes of ADR 0012 section 3, by tag.
_HTML_LINKS = {"a": frozenset({"href"}), "img": frozenset({"src", "srcset"})}
# Any href/src/srcset at all, to report what the tag scanner cannot read.
_HTML_LENIENT = re.compile(
    r"""(?<![\w-])(?P<name>href|src|srcset)\s*=\s*"""
    r"""(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<uq>[^\s>]+))""",
    flags=re.IGNORECASE,
)
_SRCSET_URL = re.compile(r"(?:^|,)\s*(?P<url>[^\s,]+)")
_UNQUOTED_UNSAFE = re.compile(r"""[\s"'=<>`]""")
_HTML_TOKENS = frozenset({"html_inline", "html_block"})
_CODE_TOKENS = frozenset({"fence", "code_block", "code_inline"})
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
    """

    start: int
    end: int
    value: str
    html: bool
    image: bool
    uses: int = 0
    quoted: bool = True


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
    """

    start: int
    end: int
    value: str
    html: bool
    image: bool = False
    quoted: bool = True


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


def _html_candidates(text: str) -> Iterator[_Candidate]:
    """Read link and image attributes of ``<a>`` and ``<img>`` tags.

    Attributes are tokenized one by one, so quoted values may contain ``>``,
    unquoted values are read, entities are decoded and every ``srcset`` URL
    is its own candidate.

    Args:
        text: Markdown body.

    Yields:
        HTML candidates in document order.
    """
    for tag in _HTML_TAG.finditer(text):
        wanted = _HTML_LINKS.get(tag["tag"].lower())
        if wanted is None:
            continue
        position = tag.end()
        while (
            match := _HTML_ATTRIBUTE.match(text, position)
        ) and match.end() > position:
            position = match.end()
            group = next(
                (name for name in ("dq", "sq", "uq") if match[name] is not None), None
            )
            name = match["name"].lower()
            if group is None or name not in wanted:
                continue
            start, end = match.start(group), match.end(group)
            image = tag["tag"].lower() == "img"
            if name == "srcset":
                for url in _SRCSET_URL.finditer(text[start:end]):
                    yield _Candidate(
                        start=start + url.start("url"),
                        end=start + url.end("url"),
                        value=html_text.unescape(url["url"]),
                        html=True,
                        image=True,
                        quoted=group != "uq",
                    )
            elif end > start:
                yield _Candidate(
                    start=start,
                    end=end,
                    value=html_text.unescape(text[start:end]),
                    html=True,
                    image=image,
                    quoted=group != "uq",
                )


def _candidates(body: str, known: frozenset[str]) -> list[_Candidate]:
    """Locate every span that may be a destination, without proving it.

    A Markdown candidate is kept only when its value is a destination the
    parser reported for the original body, so prose such as ``Example [1]:``
    cannot swallow the text after it.

    Args:
        body: Markdown body.
        known: Destinations parsed from the original body.

    Returns:
        Non-overlapping candidates in document order.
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
    found.extend(_html_candidates(body))
    kept: list[_Candidate] = []
    for item in sorted(found, key=lambda item: (item.start, item.end)):
        if not kept or item.start >= kept[-1].end:
            kept.append(item)
    return kept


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


def _lenient_html(contents: Iterable[str]) -> Counter[str]:
    """Collect every href, src and srcset URL in HTML, however written.

    Args:
        contents: HTML token contents.

    Returns:
        Decoded values, to report any the tag scanner could not prove.
    """
    values: Counter[str] = Counter()
    for content in contents:
        for match in _HTML_LENIENT.finditer(content):
            value = next(
                match[name] for name in ("dq", "sq", "uq") if match[name] is not None
            )
            if match["name"].lower() == "srcset":
                values.update(
                    html_text.unescape(url["url"])
                    for url in _SRCSET_URL.finditer(value)
                )
            elif value:
                values[html_text.unescape(value)] += 1
    return values


def destinations(body: str) -> tuple[tuple[Destination, ...], Counter[str]]:
    """Prove every link, image and HTML destination of a body in one parse.

    Each candidate span is replaced by a unique placeholder and the body is
    parsed once. A placeholder that comes back as a link, image or reference
    destination, or inside an HTML token, is a real destination; one inside
    code or prose is not. The placeholder parse must have the same token
    structure as the original and account for its destinations exactly.

    Args:
        body: Markdown body without frontmatter.

    Returns:
        Proven destinations in document order, and the values of destinations
        that could not be proven (Markdown or HTML), which are never edited.
    """
    original = _parse(body)
    expected = Counter(href for href, _image in original.hrefs if href)
    lenient = _lenient_html(original.html)
    candidates = _candidates(body, frozenset(expected))
    marker = "aisdest"
    while marker in body:
        marker += "x"
    pieces, position = [], 0
    for index, candidate in enumerate(candidates):
        pieces.extend([body[position : candidate.start], f"{marker}{index:07d}"])
        position = candidate.end
    pieces.append(body[position:])
    proof = _parse("".join(pieces))
    pattern = re.compile(re.escape(marker) + r"(\d{7})")
    markdown: dict[int, tuple[bool, int]] = {}
    mapped: Counter[str] = Counter()
    for href, image in proof.hrefs:
        match = pattern.fullmatch(href)
        if match and not candidates[int(match[1])].html:
            index = int(match[1])
            seen, uses = markdown.get(index, (False, 0))
            markdown[index] = (seen or image, uses + 1)
            mapped[candidates[index].value] += 1
        elif href:
            mapped[href] += 1
    if mapped != expected or [kind for kind, _ in proof.structure] != [
        kind for kind, _ in original.structure
    ]:
        return (), expected + lenient
    in_html = {int(item) for content in proof.html for item in pattern.findall(content)}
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
        )
        for index in in_html
        if candidates[index].html
    )
    located = {item.value for item in proven if not item.html}
    unproven = Counter(
        {value: count for value, count in expected.items() if value not in located}
    )
    unproven.update(lenient - Counter(item.value for item in proven if item.html))
    return tuple(sorted(proven, key=lambda item: item.start)), unproven


def _html_value(destination: Destination, new: str) -> str:
    """Write a replacement HTML attribute value safely.

    Args:
        destination: Proven HTML destination.
        new: Replacement URL.

    Returns:
        Entity-escaped value, quoted when an unquoted value needs it.
    """
    escaped = html_text.escape(new, quote=True)
    if not destination.quoted and _UNQUOTED_UNSAFE.search(escaped):
        return f'"{escaped}"'
    return escaped


def apply_edits(*, body: str, edits: Iterable[tuple[Destination, str]]) -> str | None:
    """Replace destination spans in one pass and verify the result once.

    Markdown destinations are written in angle brackets; HTML attribute values
    are entity-escaped in place. The edited body is reparsed once: its token
    structure and code must be unchanged, its Markdown destinations must be
    exactly the expected ones, and each HTML replacement must sit in HTML.

    Args:
        body: Markdown body the destinations were proven in.
        edits: Proven destinations and their replacements.

    Returns:
        The edited body, or None when the reparse disagrees.
    """
    ordered = sorted(edits, key=lambda item: item[0].start)
    if not ordered:
        return body
    original = _parse(body)
    expected = Counter(href for href, _image in original.hrefs if href)
    written: Counter[str] = Counter()
    pieces, position = [], 0
    for destination, new in ordered:
        if destination.html:
            value = _html_value(destination, new)
            written[value] += 1
        else:
            value = "<" + new + ">"
            expected[destination.value] -= destination.uses
            expected[_COMMONMARK.normalizeLink(new)] += destination.uses
        pieces.extend([body[position : destination.start], value])
        position = destination.end
    pieces.append(body[position:])
    edited = "".join(pieces)
    result = _parse(edited)
    html = "".join(result.html)
    if (
        result.structure != original.structure
        or Counter(href for href, _image in result.hrefs if href) != +expected
        or any(html.count(value) < count for value, count in written.items())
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
    edited = apply_edits(body=body, edits=edits)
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
