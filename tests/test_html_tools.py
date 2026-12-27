from __future__ import annotations

import time

import pytest

from translator.text.html import (
    chunk_html,
    estimate_tokens,
    extract_segments,
    inject_segments,
    repair_untagged_output,
    sanitize_output,
    tag_names,
)


def test_estimate_tokens_cjk_heavier_than_latin() -> None:
    assert estimate_tokens("好" * 100) > estimate_tokens("a" * 100)


def test_chunk_html_returns_single_chunk_when_small() -> None:
    html = "<p>hello</p><p>world</p>"
    assert chunk_html(html, max_tokens=1000) == [html]


def test_chunk_html_splits_on_block_boundaries() -> None:
    paragraphs = [f"<p>{'好' * 50}</p>" for _ in range(10)]
    html = "".join(paragraphs)
    chunks = chunk_html(html, max_tokens=120)
    assert len(chunks) > 1
    assert "".join(chunks) == html
    for chunk in chunks:
        assert chunk.startswith("<p>") and chunk.endswith("</p>")


def test_chunk_html_keeps_oversized_element_whole() -> None:
    html = f"<p>{'好' * 500}</p>"
    assert chunk_html(html, max_tokens=100) == [html]


def test_extract_segments_skips_untranslatable() -> None:
    html = (
        '<p>hello</p><code>x = 1</code><span translate="no">Xiao</span>'
        "<script>var a;</script><p>  </p><p>world</p>"
    )
    _, nodes = extract_segments(html)
    assert [str(n) for n in nodes] == ["hello", "world"]


def test_tag_names_order() -> None:
    assert tag_names("<p>a<b>c</b></p><p>d</p>") == ["p", "b", "p"]


@pytest.mark.parametrize(
    ("source", "output", "expected_wraps"),
    [
        ("<p>好</p><p>吗</p>", "hello\n\nthere", True),
        ("<p>好</p>", "<p>hello</p>", False),  # output already tagged
        ("plain source", "plain output", False),  # source had no tags
    ],
)
def test_repair_untagged_output(source: str, output: str, expected_wraps: bool) -> None:
    repaired = repair_untagged_output(source, output)
    if expected_wraps:
        assert repaired == "<p>hello</p><p>there</p>"
    else:
        assert repaired is None


# -- cost does not grow with the shape of the markup ---------------------------
#
# Each of these took from a quarter of a minute to several minutes before, on a
# page well under the request limit. The bound is loose on purpose: it tells a
# walk that is linear from one that is not, on any machine.

_HOSTILE_SHAPES = {
    "nested": "<p>" + "<i>" * 20_000 + "x" + "</i>" * 20_000 + "</p>",
    "unclosed": "<p>" + "<i>a" * 20_000 + "</p>",
    "unknown siblings": "<p>" + "<font>x</font>" * 40_000 + "</p>",
    "removed siblings": "<p>" + "<script>1</script>" * 40_000 + "</p>",
    "comments": "<p>" + "<!---->" * 60_000 + "</p>",
    "deep, then wide": "<div>" * 3_000 + "<b>x</b>" * 30_000 + "</div>" * 3_000,
}


@pytest.mark.parametrize("shape", sorted(_HOSTILE_SHAPES))
def test_sanitize_output_is_linear_in_hostile_markup(shape: str) -> None:
    started = time.perf_counter()
    sanitize_output("<p>x</p>", _HOSTILE_SHAPES[shape])
    assert time.perf_counter() - started < 20


@pytest.mark.parametrize("shape", sorted(_HOSTILE_SHAPES))
def test_segments_are_linear_in_hostile_markup(shape: str) -> None:
    started = time.perf_counter()
    soup, nodes = extract_segments(_HOSTILE_SHAPES[shape])
    inject_segments(soup, nodes, ["t"] * len(nodes))
    assert time.perf_counter() - started < 20


def test_inject_segments_escapes_and_keeps_the_markup() -> None:
    html = (
        '<p class="a b">one<br/><i title="x &amp; y">two</i></p><pre>raw</pre><!--c-->'
    )
    soup, nodes = extract_segments(html)
    assert [str(n) for n in nodes] == ["one", "two"]
    out = inject_segments(soup, nodes, ["1 < 2", "Tom & Jerry"])
    assert out == (
        '<p class="a b">1 &lt; 2<br/><i title="x &amp; y">Tom &amp; Jerry</i></p>'
        "<pre>raw</pre><!--c-->"
    )


def test_inject_segments_needs_a_text_for_every_node() -> None:
    soup, nodes = extract_segments("<p>one</p><p>two</p>")
    with pytest.raises(ValueError):
        inject_segments(soup, nodes, ["only one"])
