"""HTML utilities: token estimation, chunking, segment extraction, validation.

Pure functions over markup — no engine, no network. The pipeline that drives an
engine over these segments lives in ``translator.core.pipeline``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString, PageElement, PreformattedString

# Tags whose text content must never be translated.
SKIP_TAGS = {"script", "style", "code", "pre"}

# Formatting a translation may use even where its source did not.
FORMATTING_TAGS = frozenset(
    {"abbr", "b", "blockquote", "br", "caption", "cite", "code", "dd", "del"}
    | {"div", "dl", "dt", "em", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i"}
    | {"ins", "li", "mark", "ol", "p", "pre", "q", "rp", "rt", "ruby", "s"}
    | {"small", "span", "strong", "sub", "sup", "table", "tbody", "td"}
    | {"tfoot", "th", "thead", "tr", "u", "ul", "wbr"}
)
# Tags that run code, load something, post somewhere, or whose content a
# browser parses by other rules than this parser does.
ACTIVE_TAGS = frozenset(
    {"applet", "audio", "base", "button", "embed", "form", "frame", "frameset"}
    | {"iframe", "input", "link", "math", "meta", "noembed", "noframes"}
    | {"noscript", "object", "plaintext", "script", "select", "source", "style"}
    | {"svg", "template", "textarea", "title", "track", "video", "xmp"}
)
# Attributes that hold prose, so a translation may change their value.
TRANSLATABLE_ATTRS = frozenset({"alt", "title"})

_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿぀-ヿㇰ-ㇿｦ-ﾟ가-힯]")


def estimate_tokens(text: str) -> int:
    """Rough token estimate: CJK ≈ 1 token/char, other text ≈ 1 token/4 chars."""
    cjk = count_cjk(text)
    return cjk + (len(text) - cjk) // 4 + 1


def count_cjk(text: str) -> int:
    return len(_CJK.findall(text))


def strip_text(html: str) -> str:
    return BeautifulSoup(html, "html.parser").get_text(" ")


def tag_names(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    return [t.name for t in soup.find_all()]


def chunk_html(html: str, max_tokens: int) -> list[str]:
    """Split HTML on top-level element boundaries into ≤ max_tokens pieces.

    A single oversized element becomes its own chunk rather than being split
    mid-markup.
    """
    if estimate_tokens(html) <= max_tokens:
        return [html]
    soup = BeautifulSoup(html, "html.parser")
    chunks: list[str] = []
    current: list[str] = []
    current_tokens = 0
    for child in soup.contents:
        piece = str(child)
        tokens = estimate_tokens(piece)
        if current and current_tokens + tokens > max_tokens:
            chunks.append("".join(current))
            current, current_tokens = [], 0
        current.append(piece)
        current_tokens += tokens
    if current:
        chunks.append("".join(current))
    return chunks


def extract_segments(html: str) -> tuple[BeautifulSoup, list[NavigableString]]:
    """Parse HTML and return the tree plus its translatable text nodes.

    One walk from the top, carrying "inside something not to translate" down.
    Asking each text node for its ancestors instead costs the nesting depth per
    node, and a small page of deeply nested tags then takes minutes.
    """
    soup = BeautifulSoup(html, "html.parser")
    nodes: list[NavigableString] = []
    stack: list[tuple[Iterator[PageElement], bool]] = [(iter(soup.contents), False)]
    while stack:
        children, blocked = stack[-1]
        child = next(children, None)
        if child is None:
            stack.pop()
        elif isinstance(child, Tag):
            skip = child.name in SKIP_TAGS or child.get("translate") == "no"
            stack.append((iter(child.contents), blocked or skip))
        elif isinstance(child, PreformattedString):
            pass  # a comment or a doctype is not prose
        elif isinstance(child, NavigableString) and not blocked and child.strip():
            nodes.append(child)
    return soup, nodes


def _tag_markup(
    soup: BeautifulSoup, name: str, attrs: dict[str, Any]
) -> tuple[str, str]:
    """The opening and closing markup of a tag, as the parser's own serializer
    writes them. A void element has no closing part."""
    shell = str(soup.new_tag(name, attrs=attrs))
    closing = f"</{name}>"
    if shell.endswith(closing):
        return shell[: -len(closing)], closing
    return shell, ""


def inject_segments(
    soup: BeautifulSoup, nodes: list[NavigableString], texts: list[str]
) -> str:
    """The markup of *soup* with each of *nodes* replaced by its translation.

    Written out in one walk and the tree left alone: replacing a node in place
    searches its parent's children for it, which is quadratic in a paragraph
    of many pieces.
    """
    replaced = {id(node): text for node, text in zip(nodes, texts, strict=True)}
    plain: dict[str, tuple[str, str]] = {}
    parts: list[str] = []
    stack: list[tuple[Iterator[PageElement], str]] = [(iter(soup.contents), "")]
    while stack:
        children, closing = stack[-1]
        child = next(children, None)
        if child is None:
            parts.append(closing)
            stack.pop()
        elif isinstance(child, Tag):
            if child.attrs:
                markup = _tag_markup(soup, child.name, child.attrs)
            else:
                markup = plain.get(child.name) or _tag_markup(soup, child.name, {})
                plain[child.name] = markup
            parts.append(markup[0])
            stack.append((iter(child.contents), markup[1]))
        elif id(child) in replaced:
            parts.append(NavigableString(replaced[id(child)]).output_ready())
        elif isinstance(child, NavigableString):
            parts.append(child.output_ready())
    return "".join(parts)


def _attributes(tag: Tag) -> dict[str, str]:
    """Attribute values as strings (the parser splits ``class`` into a list)."""
    return {
        name: " ".join(value) if isinstance(value, list) else str(value)
        for name, value in tag.attrs.items()
    }


def sanitize_output(source_html: str, output: str) -> tuple[str, int]:
    """Cut a translation's markup down to what its source had.

    An engine's reply is someone else's HTML: an LLM steered by the text it
    was translating, or a provider that is not what it claims, can add a
    script or an event handler that the caller would then show to readers.
    Translating changes text, never structure, so everything else is held to
    the source:

    - a tag survives if the source uses it or it is plain formatting; any
      other is unwrapped, keeping its text;
    - a tag that can run or load things survives only as an exact copy of one
      in the source, and is removed whole otherwise;
    - an attribute survives only with the value it has on that tag in the
      source (``title`` and ``alt`` may be translated), and never if it is an
      event handler;
    - comments are dropped.

    The result is always re-serialized, so stray ``<`` in the reply come out
    escaped instead of being left for a browser to read differently. Returns
    the markup and how many things were removed.

    The reply is read in one walk and written out as it goes, never edited in
    place. Removing or unwrapping a node in the tree searches its parent for
    it, and checking a tag's ancestors costs its depth, so a reply of a few
    kilobytes of nested tags kept a core busy for minutes.
    """
    source = BeautifulSoup(source_html, "html.parser")
    known_tags = {tag.name for tag in source.find_all(True)}
    verbatim = {str(tag) for tag in source.find_all(list(ACTIVE_TAGS))}
    known_attrs: set[tuple[str, str, str]] = set()
    translatable: set[tuple[str, str]] = set()
    for tag in source.find_all(True):
        for name, value in _attributes(tag).items():
            known_attrs.add((tag.name, name, value))
            if name in TRANSLATABLE_ATTRS:
                translatable.add((tag.name, name))

    soup = BeautifulSoup(output, "html.parser")
    removed = 0
    plain: dict[str, tuple[str, str]] = {}
    parts: list[str] = []
    stack: list[tuple[Iterator[PageElement], str]] = [(iter(soup.contents), "")]
    while stack:
        children, closing = stack[-1]
        child = next(children, None)
        if child is None:
            parts.append(closing)
            stack.pop()
            continue
        if isinstance(child, PreformattedString):
            removed += 1
            continue
        if isinstance(child, NavigableString):
            parts.append(child.output_ready())
            continue
        if not isinstance(child, Tag):
            continue
        if child.name in ACTIVE_TAGS:
            whole = str(child)
            if whole in verbatim:
                parts.append(whole)
            else:
                removed += 1
            continue
        if child.name not in known_tags and child.name not in FORMATTING_TAGS:
            removed += 1
            stack.append((iter(child.contents), ""))  # unwrapped: its text stays
            continue
        kept: dict[str, Any] = {}
        for name, value in _attributes(child).items():
            if name.lower().startswith("on") or not (
                (child.name, name, value) in known_attrs
                or (child.name, name) in translatable
            ):
                removed += 1
            else:
                kept[name] = child.attrs[name]
        if kept:
            markup = _tag_markup(soup, child.name, kept)
        else:
            markup = plain.get(child.name) or _tag_markup(soup, child.name, {})
            plain[child.name] = markup
        parts.append(markup[0])
        stack.append((iter(child.contents), markup[1]))
    return "".join(parts), removed


def repair_untagged_output(source_html: str, output: str) -> str | None:
    """If the engine returned plain text for tagged input, re-wrap it in
    paragraphs. Returns None when no repair applies."""
    if not tag_names(source_html) or tag_names(output):
        return None
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", output) if p.strip()]
    if not paragraphs:
        return None
    return "".join(f"<p>{p}</p>" for p in paragraphs)
