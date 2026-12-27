"""Glossary handling: request-scoped filtering and forced terminology.

:func:`filter_glossary` narrows a caller's glossary to the terms a given source
text actually contains, so prompts and dictionaries stay small.

Machine-translation engines that can't take a glossary get terms enforced by
substitution: each source term is replaced with a single private-use-area
placeholder codepoint before translation, then the placeholder is swapped for
the target term in the result. Single-codepoint placeholders are the least
likely thing for an engine to split, reorder, or translate — but this is
best-effort: an engine that drops unknown symbols will lose the term. Engines
with native forced-terminology (e.g. Bing's ``mstrans:dictionary``) should use
that instead.
"""

from __future__ import annotations

from collections.abc import Iterable

_PUA_START = 0xE000
_PUA_END = 0xF8FF  # end of the BMP Private Use Area


def filter_glossary(glossary: dict[str, str], sources: Iterable[str]) -> dict[str, str]:
    """Keep only terms that actually occur in the source text, to save tokens."""
    if not glossary:
        return {}
    haystack = "\n".join(sources)
    return {k: v for k, v in glossary.items() if k in haystack}


# What a term an engine proposes may look like. A name or a phrase fits easily;
# a sentence, a block of instructions or a piece of markup does not.
MAX_NEW_TERMS = 50
MAX_TERM_SOURCE_CHARS = 64
MAX_TERM_TARGET_CHARS = 128
_NOT_IN_A_TERM = frozenset("<>\r\n\t")


def accept_new_terms(
    proposed: dict[str, str], source_text: str, known: dict[str, str]
) -> dict[str, str]:
    """The terms an engine proposed that are fit to hand back to the caller.

    The engine read the chapter, and the chapter can talk to it, so a proposal
    is a stranger's text. The caller stores what comes back and sends it with
    every later chapter of the novel, so one steered reply could otherwise
    plant instructions, a wrong translation of a common word, or thousands of
    entries, for good. A term is kept when it is short, single-line and free
    of markup, is not known already, and its source occurs in the chapter's
    text (its text, not its markup: a tag name is not a term).
    """
    accepted: dict[str, str] = {}
    for raw_source, raw_target in proposed.items():
        source, target = raw_source.strip(), raw_target.strip()
        if (
            not source
            or not target
            or source == target
            or source in known
            or len(source) > MAX_TERM_SOURCE_CHARS
            or len(target) > MAX_TERM_TARGET_CHARS
            or not _NOT_IN_A_TERM.isdisjoint(source)
            or not _NOT_IN_A_TERM.isdisjoint(target)
            or source not in source_text
        ):
            continue
        accepted[source] = target
        if len(accepted) == MAX_NEW_TERMS:
            break
    return accepted


def protect(text: str, glossary: dict[str, str]) -> tuple[str, dict[str, str]]:
    """Replace glossary source terms in ``text`` with placeholder codepoints.

    Returns the protected text and a placeholder -> target-term map to pass to
    :func:`reinject` after translation.
    """
    if not glossary or not text:
        return text, {}
    mapping: dict[str, str] = {}
    # Longest terms first so a term that contains a shorter one wins.
    for src, dst in sorted(glossary.items(), key=lambda kv: len(kv[0]), reverse=True):
        if not src or src not in text:
            continue
        codepoint = _PUA_START + len(mapping)
        if codepoint > _PUA_END:
            break  # placeholder space exhausted; leave remaining terms untouched
        placeholder = chr(codepoint)
        text = text.replace(src, placeholder)
        mapping[placeholder] = dst
    return text, mapping


def reinject(text: str, mapping: dict[str, str]) -> str:
    """Swap placeholders produced by :func:`protect` for their target terms."""
    for placeholder, dst in mapping.items():
        text = text.replace(placeholder, dst)
    return text
