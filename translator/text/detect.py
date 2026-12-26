"""Local language detection: Unicode script heuristics + a tiny model.

No network calls and no engine quota. Hangul and kana identify Korean and
Japanese near-perfectly; hanzi-only text (ambiguous between Chinese and a
kanji-only Japanese title) and everything else goes through
fastText's 1 MB language model, which ships with the package.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from bs4 import BeautifulSoup

from .langid import LanguageModel

_HANGUL = re.compile(r"[가-힯ᄀ-ᇿ㄰-㆏]")
_KANA = re.compile(r"[぀-ヿㇰ-ㇿｦ-ﾟ]")
_HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")

# Detection quality saturates quickly; cap work on chapter-sized inputs.
_MAX_CHARS = 4000

# Hanzi may only claim zh when it dominates the text; a latin-script sentence
# quoting a few hanzi terms (names, titles) belongs to the statistical detector.
_MIN_HAN_FRACTION = 0.25

# The model always names a language; wrong names mostly score below this.
_MIN_CONFIDENCE = 0.3

_MODEL_PATH = Path(__file__).with_name("lid.176.ftz")


@dataclass(frozen=True)
class Detection:
    language: str
    confidence: float


UNKNOWN = Detection("und", 0.0)


def _strip_html(text: str) -> str:
    if "<" in text and ">" in text:
        return BeautifulSoup(text, "html.parser").get_text(" ")
    return text


@lru_cache(maxsize=1)
def _model() -> LanguageModel:
    return LanguageModel(_MODEL_PATH)


def _statistical_detect(text: str) -> Detection:
    if not any(char.isalpha() for char in text):
        return UNKNOWN
    scores = _model().scores(text.lower() if text.isupper() else text)
    # Languages without an ISO 639-1 code have three letters in the model.
    code = max((c for c in scores if len(c) == 2), key=scores.__getitem__)
    if scores[code] < _MIN_CONFIDENCE:
        return UNKNOWN
    return Detection(code, round(scores[code], 4))


def detect_code(text: str) -> str | None:
    """The detected ISO 639-1 code for ``text``, or ``None`` when unknown.

    A convenience over ``detect_language`` for callers that only want the code
    and treat ``"und"`` as "no answer". Stays a free function (never a service
    method) so it never constructs an event loop.
    """
    code = detect_language(text).language
    return None if code == UNKNOWN.language else code


def detect_language(text: str) -> Detection:
    plain = _strip_html(text)[:_MAX_CHARS].strip()
    if not plain:
        return UNKNOWN

    hangul = len(_HANGUL.findall(plain))
    kana = len(_KANA.findall(plain))
    han = len(_HAN.findall(plain))
    cjk = hangul + kana + han

    if cjk:
        # Any meaningful kana presence means Japanese: Chinese and Korean
        # text never mixes kana in, while Japanese prose is mostly kana+kanji.
        if kana >= 2 or (kana >= 1 and han >= 1):
            return Detection("ja", min(0.99, 0.8 + 0.05 * kana))
        if hangul > 0 and hangul >= han:
            return Detection("ko", min(0.99, 0.8 + 0.02 * hangul))
        # Hanzi-only: statistically Chinese, but a kanji-only Japanese title
        # is indistinguishable — report zh with honest, size-scaled confidence.
        if han > 0 and han >= hangul and han / len(plain) >= _MIN_HAN_FRACTION:
            return Detection("zh", min(0.95, 0.6 + 0.01 * han))

    return _statistical_detect(plain)
