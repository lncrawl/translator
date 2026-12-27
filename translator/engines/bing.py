"""Bing / Microsoft Translator engine — keyless, via Edge's translate endpoint.

`edge.microsoft.com/translate/translatetext` is what Edge's built-in page
translator posts to. It takes a JSON array of strings and needs no account, key
or token. (The token endpoint this engine used before, `/translate/auth`, was
removed by Microsoft and answers 404.) The endpoint always reads its input as
HTML, so plain segments are escaped on the way in and unescaped on the way out.
Glossary terms are enforced with the service's own `<mstrans:dictionary>`
markup, which forces an exact translation for a wrapped span.

Unofficial free use of a Microsoft endpoint — a best-effort fallback lane, not
an SLA'd provider. It can change or throttle without notice.
"""

from __future__ import annotations

import re
from html import escape, unescape

import httpx

from ..schemas import HtmlContext
from ..text.languages import base as base_lang
from .base import (
    EngineError,
    EngineSettings,
    ErrorKind,
    HtmlResult,
    HtmlSupport,
    setting,
)
from .http import HttpEngine

_TRANSLATE_URL = "https://edge.microsoft.com/translate/translatetext"
# MS caps a request at 50k chars across the whole array; stay well under it.
_MAX_INPUT_TOKENS = 20_000

# Microsoft Translator codes. Chinese needs a script; other languages use the
# base subtag, which matches MS's format.
_CODES = {
    "zh": "zh-Hans",
    "zh-Hans": "zh-Hans",
    "zh-Hant": "zh-Hant",
}


def lang_code(tag: str) -> str:
    """Microsoft Translator code; base subtag for anything unmapped."""
    return _CODES.get(tag) or base_lang(tag)


class BingEngineSettings(EngineSettings):
    # The service caps a request at 50k characters across the whole array;
    # declaring the ceiling here means config cannot ask for more and the
    # dashboard shows the limit, instead of a silent clamp at call time.
    max_input_tokens: int | None = setting(
        "Max input tokens",
        secret=False,
        default=_MAX_INPUT_TOKENS,
        gt=0,
        le=_MAX_INPUT_TOKENS,
        description="Bounded by what Microsoft Translator accepts per request.",
    )


class BingEngine(HttpEngine):
    KIND = "bing"
    HTML = HtmlSupport.NATIVE
    READ_TIMEOUT = 120.0
    ENGINE_SETTINGS = BingEngineSettings

    @staticmethod
    def _apply_glossary(text: str, glossary: dict[str, str]) -> str:
        """Wrap glossary source terms in the service's forced-translation markup.

        A single non-overlapping pass (longest terms first) so a term already
        wrapped isn't rewrapped when a shorter term is a substring of it.
        """
        terms = sorted((src for src in glossary if src), key=len, reverse=True)
        if not terms:
            return text
        pattern = re.compile("|".join(re.escape(src) for src in terms))

        def wrap(match: re.Match[str]) -> str:
            src = match.group(0)
            dst = escape(glossary[src], quote=True)
            return f'<mstrans:dictionary translation="{dst}">{src}</mstrans:dictionary>'

        return pattern.sub(wrap, text)

    async def _translate(
        self,
        texts: list[str],
        *,
        source_lang: str | None,
        target_lang: str,
    ) -> list[str]:
        params = {"to": lang_code(target_lang)}
        if source_lang:
            params["from"] = lang_code(source_lang)
        try:
            response = await self._client.post(
                _TRANSLATE_URL, params=params, json=texts
            )
        except httpx.HTTPError as exc:
            raise self.transport_error(exc) from exc
        if response.status_code != 200:
            raise self.classify_http_error(response)
        try:
            data = response.json()
            results = [str(item["translations"][0]["text"]) for item in data]
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise self.malformed() from exc
        return self.expect_count(results, len(texts))

    def classify_http_error(self, response: httpx.Response) -> EngineError:
        if response.status_code == 429:
            return self.status_error(response, ErrorKind.QUOTA)
        return super().classify_http_error(response)

    async def translate_segments(
        self,
        segments: list[str],
        *,
        source_lang: str | None,
        target_lang: str,
        glossary: dict[str, str],
        context: str | None = None,
    ) -> list[str]:
        if not segments:
            return []
        # The endpoint reads everything as HTML, so a bare `<` or `&` in plain
        # text has to be escaped, and the glossary's terms with it to still match.
        terms = {escape(src, quote=False): dst for src, dst in glossary.items()}
        prepared = [
            self._apply_glossary(escape(s, quote=False), terms) for s in segments
        ]
        translated = await self._translate(
            prepared, source_lang=source_lang, target_lang=target_lang
        )
        return [unescape(t) for t in translated]

    async def translate_html(
        self,
        html: str,
        *,
        source_lang: str | None,
        target_lang: str,
        glossary: dict[str, str],
        context: HtmlContext | None = None,
        extract_terms: bool = True,
    ) -> HtmlResult:
        prepared = self._apply_glossary(html, glossary)
        translated = await self._translate(
            [prepared], source_lang=source_lang, target_lang=target_lang
        )
        return HtmlResult(html=translated[0])
