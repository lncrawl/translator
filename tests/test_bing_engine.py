from __future__ import annotations

import json

import httpx
import pytest
from helpers import make_resolved

from translator.engines.base import ErrorKind, HtmlSupport
from translator.engines.bing import BingEngine


def make_engine(handler: httpx.MockTransport) -> BingEngine:
    config = make_resolved("bing", kind="bing", requires_key=False)
    engine = BingEngine(config)
    engine._client = httpx.AsyncClient(transport=handler)
    return engine


def _handler(translate: httpx.Response) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: translate)


def _reply(*texts: str) -> httpx.Response:
    return httpx.Response(200, json=[{"translations": [{"text": t}]} for t in texts])


def test_capabilities_are_html_native() -> None:
    engine = make_engine(_handler(httpx.Response(200, json=[])))
    caps = engine.capabilities
    assert caps.html is HtmlSupport.NATIVE
    assert caps.glossary is True


async def test_translate_segments_aligns_and_maps_language() -> None:
    seen: dict[str, object] = {}

    def route(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url.copy_with(query=None))
        seen["params"] = dict(request.url.params)
        seen["auth"] = request.headers.get("Authorization")
        seen["body"] = json.loads(request.content)
        return _reply("Xiao Yan", "Dou Qi")

    engine = make_engine(httpx.MockTransport(route))
    out = await engine.translate_segments(
        ["萧炎", "斗气"], source_lang="zh", target_lang="en", glossary={}
    )
    assert out == ["Xiao Yan", "Dou Qi"]
    # One keyless request: no token is fetched first, and none is sent.
    assert seen["url"] == "https://edge.microsoft.com/translate/translatetext"
    assert seen["auth"] is None
    assert seen["body"] == ["萧炎", "斗气"]
    params = seen["params"]
    assert isinstance(params, dict)
    assert params["to"] == "en"
    assert params["from"] == "zh-Hans"  # zh canonicalizes to a script for MS


async def test_no_source_language_leaves_detection_to_the_service() -> None:
    seen: dict[str, object] = {}

    def route(request: httpx.Request) -> httpx.Response:
        seen["params"] = dict(request.url.params)
        return _reply("Hi")

    engine = make_engine(httpx.MockTransport(route))
    await engine.translate_segments(
        ["你好"], source_lang=None, target_lang="en", glossary={}
    )
    assert seen["params"] == {"to": "en"}


async def test_translate_html_sends_the_markup_as_it_is() -> None:
    seen: dict[str, object] = {}

    def route(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return _reply("<p>Tom &amp; Jerry</p>")

    engine = make_engine(httpx.MockTransport(route))
    result = await engine.translate_html(
        "<p>汤姆 &amp; 杰瑞</p>", source_lang="zh", target_lang="en", glossary={}
    )
    assert seen["body"] == ["<p>汤姆 &amp; 杰瑞</p>"]
    assert result.html == "<p>Tom &amp; Jerry</p>"


async def test_plain_segments_are_escaped_for_the_html_only_endpoint() -> None:
    seen: dict[str, object] = {}

    def route(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return _reply("if a &lt; b &amp;&amp; c &gt; d")

    engine = make_engine(httpx.MockTransport(route))
    out = await engine.translate_segments(
        ["如果 a < b && c > d"], source_lang="zh", target_lang="en", glossary={}
    )
    assert seen["body"] == ["如果 a &lt; b &amp;&amp; c &gt; d"]
    assert out == ["if a < b && c > d"]


async def test_glossary_wraps_terms_in_dictionary_markup() -> None:
    seen: dict[str, object] = {}

    def route(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return _reply("Xiao Yan")

    engine = make_engine(httpx.MockTransport(route))
    await engine.translate_segments(
        ["萧炎 出现了"],
        source_lang="zh",
        target_lang="en",
        glossary={"萧炎": "Xiao Yan"},
    )
    body = seen["body"]
    assert isinstance(body, list)
    assert (
        '<mstrans:dictionary translation="Xiao Yan">萧炎</mstrans:dictionary>'
        in body[0]
    )


async def test_a_glossary_term_with_an_ampersand_still_matches() -> None:
    seen: dict[str, object] = {}

    def route(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return _reply("R&amp;D")

    engine = make_engine(httpx.MockTransport(route))
    out = await engine.translate_segments(
        ["研&发 部"], source_lang="zh", target_lang="en", glossary={"研&发": "R&D"}
    )
    body = seen["body"]
    assert isinstance(body, list)
    assert (
        '<mstrans:dictionary translation="R&amp;D">研&amp;发</mstrans:dictionary>'
        in body[0]
    )
    assert out == ["R&D"]


async def test_429_is_quota() -> None:
    engine = make_engine(_handler(httpx.Response(429, text="rate limited")))
    with pytest.raises(Exception) as excinfo:
        await engine.translate_segments(
            ["hi"], source_lang="en", target_lang="zh", glossary={}
        )
    assert getattr(excinfo.value, "kind", None) is ErrorKind.QUOTA


async def test_a_refused_request_is_fatal() -> None:
    engine = make_engine(_handler(httpx.Response(400, text="too large")))
    with pytest.raises(Exception) as excinfo:
        await engine.translate_segments(
            ["hi"], source_lang="en", target_lang="zh", glossary={}
        )
    assert getattr(excinfo.value, "kind", None) is ErrorKind.FATAL


async def test_a_reply_of_the_wrong_shape_is_transient() -> None:
    engine = make_engine(_handler(httpx.Response(200, json={"error": "nope"})))
    with pytest.raises(Exception) as excinfo:
        await engine.translate_segments(
            ["hi"], source_lang="en", target_lang="zh", glossary={}
        )
    assert getattr(excinfo.value, "kind", None) is ErrorKind.TRANSIENT
