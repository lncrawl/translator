from __future__ import annotations

import pytest

from translator.text.detect import detect_code, detect_language


def test_chinese_prose() -> None:
    d = detect_language("萧炎盯着面前的老者，心中充满了疑惑。斗气大陆，强者为尊。")
    assert d.language == "zh"
    assert d.confidence > 0.5


def test_japanese_prose_with_kana() -> None:
    d = detect_language("彼は静かに部屋へ入って、窓の外を眺めていた。")
    assert d.language == "ja"
    assert d.confidence > 0.8


def test_korean_prose() -> None:
    d = detect_language("그는 조용히 방으로 들어가 창밖을 바라보았다.")
    assert d.language == "ko"
    assert d.confidence > 0.8


def test_english_prose() -> None:
    d = detect_language("He quietly entered the room and stared out the window.")
    assert d.language == "en"


def test_html_is_stripped_before_detection() -> None:
    d = detect_language("<p>그는 <b>조용히</b> 방으로 들어갔다.</p>")
    assert d.language == "ko"


def test_empty_input_is_unknown() -> None:
    assert detect_language("   ").language == "und"
    assert detect_language("<p></p>").language == "und"


def test_hanzi_only_title_reports_zh_with_moderate_confidence() -> None:
    # A kanji-only Japanese title is indistinguishable from Chinese;
    # we report zh but must not claim near-certainty on a short title.
    d = detect_language("転生賢者")
    assert d.language == "zh"
    assert d.confidence < 0.8


def test_latin_text_quoting_hanzi_terms_is_not_chinese() -> None:
    # A few hanzi names inside latin-script prose must not hijack detection;
    # the statistical detector judges the dominant script instead.
    d = detect_language("The protagonist opened the 斗气大陆 map and smiled.")
    assert d.language == "en"


def test_detect_code_returns_bare_code() -> None:
    assert detect_code("He quietly entered the room and stared out the window.") == "en"
    assert detect_code("그는 조용히 방으로 들어가 창밖을 바라보았다.") == "ko"


def test_detect_code_is_none_when_unknown() -> None:
    assert detect_code("   ") is None
    assert detect_code("<p></p>") is None


@pytest.mark.parametrize(
    "text", ["12345 67890 !@#$% ^&*()", "...", "😀😀😀", "★☆★☆", "Xiao Yan"]
)
def test_input_without_evidence_is_unknown(text: str) -> None:
    detection = detect_language(text)
    assert detection.language == "und"
    assert detection.confidence == 0.0


@pytest.mark.parametrize(
    ("code", "text"),
    [
        ("es", "La puerta se abrió lentamente y ella entró en la habitación."),
        ("pt", "Ele abriu a porta devagar e olhou para a rua vazia."),
        ("fr", "Il entra dans la chambre sans faire de bruit."),
        ("id", "Dia membuka pintu perlahan dan melihat ke luar jendela."),
        ("vi", "Hắn chậm rãi mở cửa và nhìn ra ngoài cửa sổ."),
        ("tr", "Kapıyı yavaşça açtı ve pencereden dışarı baktı."),
        ("ru", "Он тихо вошёл в комнату и посмотрел в окно."),
        ("ar", "فتح الباب ببطء ونظر من النافذة."),
        ("th", "เขาเปิดประตูช้าๆ แล้วมองออกไปนอกหน้าต่าง"),
    ],
)
def test_other_languages(code: str, text: str) -> None:
    detection = detect_language(text)
    assert detection.language == code
    assert 0.3 <= detection.confidence <= 1.0
