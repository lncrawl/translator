"""The guarantees the service makes to an operator who does not trust every
caller: who gets in, where stored keys may go, and what leaves in a reply."""

from __future__ import annotations

import asyncio
import os
import stat
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from helpers import FakeEngine, make_config, make_resolved

from translator.config import AppConfig, save_config
from translator.core import Router
from translator.engines.base import EngineError, HtmlResult
from translator.engines.openai_compat import OpenAICompatEngine
from translator.schemas import MAX_GLOSSARY_TERMS, HtmlContext
from translator.server import create_app
from translator.server.editing import apply_edit
from translator.server.middleware import MAX_BODY_BYTES
from translator.server.secrets import SECRET_PLACEHOLDER
from translator.text.html import sanitize_output

API_KEY = "sk-real-token-1"

KEYED_CONFIG = {
    "providers": [
        {
            "id": "p1",
            "kind": "openai",
            "settings": {"base_url": "http://one/v1", "api_key": API_KEY},
        },
    ],
    "engines": [{"id": "e1", "provider": "p1", "settings": {"model": "m1"}}],
    "routing": {"chapter": ["e1"], "short_text": ["e1"]},
}


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    config = AppConfig.model_validate(KEYED_CONFIG)
    return TestClient(create_app(config, config_path=tmp_path / "config.yml"))


def stored_settings(client: TestClient) -> dict[str, Any]:
    provider = client.app.state.store.config.provider("p1")  # type: ignore[attr-defined]
    assert provider is not None
    return dict(provider.settings)


# -- a stored key stays with its endpoint ---------------------------------------


@pytest.mark.parametrize(
    "settings",
    [
        {"base_url": "http://evil/v1"},
        {"base_url": "http://evil/v1", "api_key": SECRET_PLACEHOLDER},
    ],
)
def test_patch_cannot_move_a_stored_key_to_another_endpoint(
    client: TestClient, settings: dict[str, str]
) -> None:
    resp = client.patch("/providers/p1", json={"settings": settings})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "secret_required"
    assert API_KEY not in resp.text
    assert stored_settings(client)["base_url"] == "http://one/v1"


def test_patch_endpoint_with_the_key_sent_again(client: TestClient) -> None:
    resp = client.patch(
        "/providers/p1",
        json={"settings": {"base_url": "http://new/v1", "api_key": "sk-new"}},
    )
    assert resp.status_code == 200
    assert stored_settings(client) == {"base_url": "http://new/v1", "api_key": "sk-new"}


def test_patch_endpoint_with_the_key_cleared(client: TestClient) -> None:
    resp = client.patch(
        "/providers/p1",
        json={"settings": {"base_url": "http://new/v1", "api_key": None}},
    )
    assert resp.status_code == 200
    assert stored_settings(client)["api_key"] is None


def test_patch_other_settings_keeps_the_key(client: TestClient) -> None:
    resp = client.patch("/providers/p1", json={"settings": {"rpm": 5}})
    assert resp.status_code == 200
    assert stored_settings(client)["api_key"] == API_KEY


def test_patch_kind_cannot_carry_a_stored_key(client: TestClient) -> None:
    # deepl declares `api_key` too, so the merge alone would keep the openai
    # key and send it to DeepL.
    resp = client.patch(
        "/providers/p1",
        json={"kind": "deepl", "settings": {"api_key": SECRET_PLACEHOLDER}},
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "secret_required"


def test_put_config_cannot_move_a_stored_key(client: TestClient) -> None:
    config = client.get("/config").json()
    config["providers"][0]["settings"]["base_url"] = "http://evil/v1"
    resp = client.put("/config", json=config)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "secret_required"
    assert stored_settings(client)["base_url"] == "http://one/v1"


# -- who gets in -----------------------------------------------------------------


@pytest.fixture
def locked() -> TestClient:
    config = make_config("fake")
    router = Router([FakeEngine("fake")], config)
    return TestClient(create_app(config, router, api_token="s3cret"))


@pytest.mark.parametrize("path", ["/", "/static/app.css", "/health", "/openapi.json"])
def test_token_leaves_the_shell_and_probe_open(locked: TestClient, path: str) -> None:
    assert locked.get(path).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "s3cret"}],
)
def test_token_required_for_the_api(
    locked: TestClient, headers: dict[str, str]
) -> None:
    for method, path in (
        ("GET", "/config"),
        ("GET", "/engines"),
        ("POST", "/translate/text"),
        ("PATCH", "/providers/fake"),
        ("POST", "/static/app.css"),
    ):
        resp = locked.request(method, path, headers=headers, json={})
        assert resp.status_code == 401, (method, path)
        assert resp.json()["error"]["code"] == "unauthorized"


def test_token_accepted(locked: TestClient) -> None:
    headers = {"Authorization": "Bearer s3cret"}
    assert locked.get("/config", headers=headers).status_code == 200
    resp = locked.post("/translate/text", headers=headers, json={"texts": ["hi"]})
    assert resp.status_code == 200


def test_forwarded_prefix_cannot_reroute_a_request() -> None:
    # A gate in front approves "/static/..." as public; the header must not
    # make the router read the same request as "/config".
    client = TestClient(create_app(make_config("fake")))
    resp = client.get("/static/config", headers={"X-Forwarded-Prefix": "/static"})
    assert resp.status_code == 404


@pytest.mark.parametrize(
    ("host", "status"),
    [
        ("localhost:8184", 200),
        ("127.0.0.1:8184", 200),
        ("[::1]:8184", 200),
        ("translator:8184", 200),
        ("listed.example", 200),
        ("LISTED.example.:8184", 200),
        ("rebind.attacker.example:8184", 400),
        ("127.0.0.1.attacker.example", 400),
    ],
)
def test_host_guard(host: str, status: int) -> None:
    app = create_app(make_config("fake"), allowed_hosts=["listed.example"])
    resp = TestClient(app).get("/health", headers={"Host": host})
    assert resp.status_code == status
    if status == 400:
        assert resp.json()["error"]["code"] == "host_not_allowed"


def test_host_guard_can_be_opened() -> None:
    app = create_app(make_config("fake"), allowed_hosts=["*"])
    resp = TestClient(app).get("/health", headers={"Host": "anything.example"})
    assert resp.status_code == 200


# -- how much may be sent ---------------------------------------------------------


async def test_body_limit_counts_a_body_with_no_declared_length() -> None:
    config = make_config("fake")
    app = create_app(config, Router([FakeEngine("fake")], config))

    async def chunks() -> AsyncIterator[bytes]:
        chunk = b" " * (1024 * 1024)
        for _ in range(MAX_BODY_BYTES // len(chunk) + 1):
            yield chunk
        yield b'{"texts": ["hi"]}'

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        resp = await c.post(
            "/detect", content=chunks(), headers={"Content-Type": "application/json"}
        )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "payload_too_large"


def test_glossary_size_is_bounded() -> None:
    config = make_config("fake")
    client = TestClient(create_app(config, Router([FakeEngine("fake")], config)))
    glossary = {f"t{i}": "x" for i in range(MAX_GLOSSARY_TERMS + 1)}
    resp = client.post("/translate/text", json={"texts": ["hi"], "glossary": glossary})
    assert resp.status_code == 422


# -- what leaves in a reply --------------------------------------------------------


async def test_upstream_body_is_logged_not_returned() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="internal-admin-page-contents")

    engine = OpenAICompatEngine(make_resolved(engine_settings={"model": "m"}))
    engine._client = httpx.AsyncClient(
        base_url="http://fake/v1", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(EngineError) as excinfo:
        await engine.translate_segments(
            ["hi"], source_lang="zh", target_lang="en", glossary={}
        )
    assert "internal-admin-page-contents" not in str(excinfo.value)
    assert "403" in str(excinfo.value)
    assert "internal-admin-page-contents" in excinfo.value.log_message


SOURCE = (
    '<p class="lead">一 <a href="https://ok.example/x">二</a></p>'
    '<img alt="cover" src="cover.jpg"><p>三</p>'
)


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        # Unchanged structure passes through.
        (
            '<p class="lead">one <a href="https://ok.example/x">two</a></p>',
            '<p class="lead">one <a href="https://ok.example/x">two</a></p>',
        ),
        ("<p>one</p><script>alert(1)</script>", "<p>one</p>"),
        ('<p onclick="alert(1)">one</p>', "<p>one</p>"),
        ('<p>one <img src="x" onerror="alert(1)"></p>', "<p>one <img/></p>"),
        ('<p><a href="javascript:alert(1)">two</a></p>', "<p><a>two</a></p>"),
        ('<p style="position:fixed">one</p>', "<p>one</p>"),
        ("<p>one</p><iframe src='//evil'></iframe>", "<p>one</p>"),
        ("<p>one</p><svg><script>alert(1)</script></svg>", "<p>one</p>"),
        # Not in the source and not formatting: unwrapped, text kept.
        ("<p><marquee>one</marquee></p>", "<p>one</p>"),
        # Formatting the source did not use is fine, without attributes.
        ('<p><em class="x">one</em></p>', "<p><em>one</em></p>"),
        # Prose attributes may be translated; the rest must match the source.
        (
            '<img alt="Cover art" src="cover.jpg">',
            '<img alt="Cover art" src="cover.jpg"/>',
        ),
        ('<img alt="Cover art" src="//evil/x.png">', '<img alt="Cover art"/>'),
        ("one < two", "one &lt; two"),
    ],
)
def test_sanitize_output(output: str, expected: str) -> None:
    assert sanitize_output(SOURCE, output)[0] == expected


def test_sanitize_output_is_safe_however_the_parser_reads_a_comment() -> None:
    # A browser ends this comment at "<!-->" and sees a live <img>. Python's
    # parser agrees or not depending on its version, so the result differs,
    # but either reading has to come out harmless.
    result, removed = sanitize_output(
        SOURCE, "<p>one<!--><img src=x onerror=alert(1)>--></p>"
    )
    assert result in ("<p>one</p>", "<p>one<img/>--&gt;</p>")
    assert removed > 0


def test_sanitize_output_keeps_an_exact_copy_of_active_source_markup() -> None:
    source = "<p>一</p><style>p { color: red }</style>"
    kept, removed = sanitize_output(source, "<p>one</p><style>p { color: red }</style>")
    assert kept == "<p>one</p><style>p { color: red }</style>"
    assert removed == 0
    changed, removed = sanitize_output(
        source, "<p>one</p><style>p { background: url(//evil) }</style>"
    )
    assert changed == "<p>one</p>"
    assert removed == 1


class HostileEngine(FakeEngine):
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
        return HtmlResult(html='<p>hello</p><img src="x" onerror="alert(1)">')


def test_translate_html_never_returns_markup_the_source_lacks() -> None:
    config = make_config("fake")
    client = TestClient(create_app(config, Router([HostileEngine("fake")], config)))
    resp = client.post("/translate/html", json={"html": "<p>你好</p>"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["html"] == "<p>hello</p>"
    assert any("removed" in warning for warning in body["warnings"])


# -- the config itself -------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_saved_config_is_private(tmp_path: Path) -> None:
    path = tmp_path / "config.yml"
    path.write_text("providers: []\n")
    path.chmod(0o644)
    save_config(AppConfig.model_validate(KEYED_CONFIG), path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert API_KEY in path.read_text()


async def test_concurrent_edits_do_not_undo_each_other() -> None:
    store = create_app(AppConfig.model_validate(KEYED_CONFIG)).state.store

    def adding(engine_id: str) -> Any:
        def edit(current: AppConfig, data: dict[str, Any]) -> None:
            data["engines"].append({"id": engine_id, "provider": "p1"})

        return edit

    await asyncio.gather(*(apply_edit(store, adding(f"x{i}")) for i in range(5)))
    assert {e.id for e in store.config.engines} == {"e1", *(f"x{i}" for i in range(5))}
    await store.close()
