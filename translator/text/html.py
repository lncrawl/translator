"""HTML utilities: token estimation, chunking, segment extraction, validation.

Pure functions over markup — no engine, no network. The pipeline that drives an
engine over these segments lives in ``translator.core.pipeline``.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup, Tag
from bs4.element import NavigableString, PreformattedString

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


def _is_translatable(node: NavigableString) -> bool:
    for parent in node.parents:
        if not isinstance(parent, Tag):
            continue
        if parent.name in SKIP_TAGS or parent.get("translate") == "no":
            return False
    return True


def extract_segments(html: str) -> tuple[BeautifulSoup, list[NavigableString]]:
    """Parse HTML and return the tree plus its translatable text nodes."""
    soup = BeautifulSoup(html, "html.parser")
    nodes = [
        node
        for node in soup.find_all(string=True)
        if node.strip() and _is_translatable(node)
    ]
    return soup, nodes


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
    for node in soup.find_all(string=True):
        if isinstance(node, PreformattedString):
            node.extract()
            removed += 1
    kept_whole: set[int] = set()  # by identity: tags compare by content
    for tag in soup.find_all(True):
        if tag.decomposed or any(id(p) in kept_whole for p in tag.parents):
            continue
        if tag.name in ACTIVE_TAGS:
            if str(tag) in verbatim:
                kept_whole.add(id(tag))
            else:
                tag.decompose()
                removed += 1
            continue
        if tag.name not in known_tags and tag.name not in FORMATTING_TAGS:
            tag.unwrap()
            removed += 1
            continue
        for name, value in _attributes(tag).items():
            if name.lower().startswith("on") or not (
                (tag.name, name, value) in known_attrs
                or (tag.name, name) in translatable
            ):
                del tag[name]
                removed += 1
    return str(soup), removed


def repair_untagged_output(source_html: str, output: str) -> str | None:
    """If the engine returned plain text for tagged input, re-wrap it in
    paragraphs. Returns None when no repair applies."""
    if not tag_names(source_html) or tag_names(output):
        return None
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", output) if p.strip()]
    if not paragraphs:
        return None
    return "".join(f"<p>{p}</p>" for p in paragraphs)
