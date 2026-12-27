"""The translation workflow: what happens around an engine call.

Source-language resolution, glossary narrowing, HTML chunking, per-chunk
context threading, and response assembly. Each entry point builds a coroutine
factory and hands it to the router, which decides *which* engine runs it and
what to do when one fails.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from ..config import FailurePolicy
from ..engines import Engine, EngineError, ErrorKind, HtmlResult, HtmlSupport
from ..schemas import (
    HtmlContext,
    TranslateHtmlRequest,
    TranslateHtmlResponse,
    TranslateTextRequest,
    TranslateTextResponse,
)
from ..text.detect import detect_language
from ..text.glossary import accept_new_terms, filter_glossary
from ..text.html import (
    chunk_html,
    extract_segments,
    inject_segments,
    sanitize_output,
    strip_text,
)
from .limits import retry_delay
from .router import Router

# Assumed context budget for an engine that declares none.
DEFAULT_CONTEXT_TOKENS = 32_000
# Fraction of an engine's context budget a single source chunk may occupy
# (the rest is for the prompt scaffold and the translated output).
SOURCE_BUDGET_FRACTION = 0.3
# How much of the preceding chunk's translation to carry forward as context.
CHUNK_TAIL_CHARS = 500
# The most requests one chapter may cost an engine. A long chapter on a small
# model is a dozen or two; past this the input was made to drain a quota.
MAX_CHUNKS = 64
# Language samples: enough text to detect from without scanning a whole chapter.
DETECT_SAMPLE_TEXTS = 20


def resolve_source_lang(
    requested: str | None, sample: str
) -> tuple[str | None, str | None]:
    """Returns (lang for engines, detected lang for the response)."""
    if requested:
        return requested, None
    detection = detect_language(sample)
    if detection.language == "und":
        return None, None
    return detection.language, detection.language


Prepared = tuple[str | None, str | None, dict[str, str]]


def _prepare_text(request: TranslateTextRequest) -> Prepared:
    """(source lang, detected lang, glossary) for a text request. Parsing,
    detection and the glossary search are CPU work on caller-sized input, so
    the entry points run this off the event loop."""
    source_lang, detected = resolve_source_lang(
        request.source_lang, "\n".join(request.texts[:DETECT_SAMPLE_TEXTS])
    )
    return source_lang, detected, filter_glossary(request.glossary, request.texts)


def _prepare_html(request: TranslateHtmlRequest) -> Prepared:
    text = strip_text(request.html)
    source_lang, detected = resolve_source_lang(request.source_lang, text)
    return source_lang, detected, filter_glossary(request.glossary, [text])


async def translate_text(
    router: Router, request: TranslateTextRequest
) -> TranslateTextResponse:
    source_lang, detected, glossary = await asyncio.to_thread(_prepare_text, request)

    async def fn(engine: Engine) -> list[str]:
        return await engine.translate_segments(
            request.texts,
            source_lang=source_lang,
            target_lang=request.target_lang,
            glossary=glossary,
            context=request.context,
        )

    translations, engine_id = await router.run(
        "short_text",
        request.engine,
        fn,
        source_lang=source_lang,
        target_lang=request.target_lang,
    )
    return TranslateTextResponse(
        translations=translations,
        detected_source_lang=detected,
        engine=engine_id,
    )


async def translate_html(
    router: Router, request: TranslateHtmlRequest
) -> TranslateHtmlResponse:
    source_lang, detected, glossary = await asyncio.to_thread(_prepare_html, request)

    async def fn(engine: Engine) -> HtmlResult:
        if engine.capabilities.html is HtmlSupport.NONE:
            return await translate_via_segments(
                engine,
                request.html,
                source_lang=source_lang,
                target_lang=request.target_lang,
                glossary=glossary,
            )
        return await translate_in_chunks(
            engine,
            request,
            source_lang=source_lang,
            glossary=glossary,
            policy=router.policy(engine.id),
            pace=lambda: router.pace(engine.id),
        )

    result, engine_id = await router.run(
        "chapter",
        request.engine,
        fn,
        source_lang=source_lang,
        target_lang=request.target_lang,
    )
    html, removed = await asyncio.to_thread(sanitize_output, request.html, result.html)
    warnings = list(result.warnings)
    if removed:
        warnings.append(
            f"removed {removed} pieces of markup the source does not have"
            " from the engine output"
        )
    return TranslateHtmlResponse(
        html=html,
        detected_source_lang=detected,
        engine=engine_id,
        new_terms={
            k: v for k, v in result.new_terms.items() if k not in request.glossary
        },
        warnings=warnings,
    )


def _chunk_budget(engine: Engine) -> int:
    budget = engine.capabilities.max_input_tokens or DEFAULT_CONTEXT_TOKENS
    configured = engine.config.engine_settings.chunk_tokens
    return configured or max(1000, int(budget * SOURCE_BUDGET_FRACTION))


async def translate_in_chunks(
    engine: Engine,
    request: TranslateHtmlRequest,
    *,
    source_lang: str | None,
    glossary: dict[str, str],
    policy: FailurePolicy | None = None,
    pace: Callable[[], Awaitable[None]] | None = None,
) -> HtmlResult:
    """Split the chapter to fit the engine's context and translate the pieces
    in order, carrying the glossary and the tail of each translation forward so
    later chunks stay consistent with earlier ones.

    The caller has already waited for the first request's turn; ``pace`` waits
    for the turn of each one after it."""
    chunks = await asyncio.to_thread(chunk_html, request.html, _chunk_budget(engine))
    if len(chunks) > MAX_CHUNKS:
        # Fatal for this engine only: one with a larger context may still fit it.
        raise EngineError(
            f"{engine.id}: the chapter needs {len(chunks)} requests on this engine,"
            f" more than the {MAX_CHUNKS} allowed",
            ErrorKind.FATAL,
        )
    warnings: list[str] = []
    if len(chunks) > 1:
        warnings.append(f"chapter split into {len(chunks)} chunks")
    if glossary and not engine.capabilities.glossary:
        warnings.append("glossary not applied: engine lacks glossary support")

    source = request.context
    parts: list[str] = []
    new_terms: dict[str, str] = {}
    running_glossary = dict(glossary)
    previous_tail = source.previous_chapter_tail if source else None
    for index, chunk in enumerate(chunks):
        if index and pace:
            await pace()
        context = HtmlContext(
            novel_title=source.novel_title if source else None,
            synopsis=source.synopsis if source else None,
            chapter_title=source.chapter_title if source else None,
            previous_chapter_tail=previous_tail,
        )
        result = await _translate_chunk(
            engine,
            chunk,
            retry=None if len(chunks) == 1 else policy or FailurePolicy(),
            pace=pace,
            source_lang=source_lang,
            target_lang=request.target_lang,
            glossary=running_glossary,
            context=context,
            extract_terms=request.extract_terms,
        )
        parts.append(result.html)
        warnings.extend(result.warnings)
        if result.new_terms:
            terms = await asyncio.to_thread(
                accept_new_terms, result.new_terms, strip_text(chunk), running_glossary
            )
            new_terms.update(terms)
            # Later chunks see terms coined earlier and continue seamlessly.
            running_glossary.update(terms)
        previous_tail = strip_text(result.html)[-CHUNK_TAIL_CHARS:]
    return HtmlResult(html="".join(parts), new_terms=new_terms, warnings=warnings)


async def _translate_chunk(
    engine: Engine,
    chunk: str,
    *,
    retry: FailurePolicy | None,
    pace: Callable[[], Awaitable[None]] | None,
    source_lang: str | None,
    target_lang: str,
    glossary: dict[str, str],
    context: HtmlContext,
    extract_terms: bool,
) -> HtmlResult:
    """One chunk, tried again by itself when the engine stumbles.

    The router retries what it was given, which is the whole chapter. With the
    chapter in many chunks, one bad reply near the end sent all of them again,
    several times over. So a chunk of a split chapter is retried here by the
    engine's own ``retry`` policy, and if it still fails the error is fatal for
    this engine: the router then moves on without starting the chapter over. A
    chapter that is a single chunk (``retry`` is ``None``) is left to the
    router, where a retry costs the same.
    """
    attempts = 1 + retry.transient_retries if retry else 1
    for attempt in range(attempts):
        try:
            return await engine.translate_html(
                chunk,
                source_lang=source_lang,
                target_lang=target_lang,
                glossary=glossary,
                context=context,
                extract_terms=extract_terms,
            )
        except EngineError as exc:
            if retry is None or exc.kind is not ErrorKind.TRANSIENT:
                raise
            if attempt == attempts - 1:
                raise EngineError(
                    str(exc),
                    ErrorKind.FATAL,
                    exc.retry_after_seconds,
                    detail=exc.detail,
                ) from exc
            await asyncio.sleep(retry_delay(retry, attempt, exc))
        if pace:
            await pace()
    raise AssertionError("unreachable")


async def translate_via_segments(
    engine: Engine,
    html: str,
    *,
    source_lang: str | None,
    target_lang: str,
    glossary: dict[str, str],
    context: str | None = None,
) -> HtmlResult:
    """Fallback for engines that cannot handle markup themselves: extract the
    translatable text nodes, translate them as segments, reinject in place."""
    soup, nodes = await asyncio.to_thread(extract_segments, html)
    if not nodes:
        return HtmlResult(html=html)
    translated = await engine.translate_segments(
        [str(n) for n in nodes],
        source_lang=source_lang,
        target_lang=target_lang,
        glossary=glossary,
        context=context,
    )
    if len(translated) != len(nodes):
        raise EngineError(
            f"{engine.id}: returned {len(translated)} segments for {len(nodes)}"
            " text nodes",
            ErrorKind.TRANSIENT,
        )
    return HtmlResult(
        html=await asyncio.to_thread(inject_segments, soup, nodes, translated),
        warnings=["segment-level translation: engine lacks HTML support"],
    )
