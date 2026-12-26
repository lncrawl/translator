from __future__ import annotations

from pathlib import Path

import pytest

from translator.text import langid
from translator.text.langid import LanguageModel

MODEL_PATH = Path(langid.__file__).with_name("lid.176.ftz")


@pytest.fixture(scope="module")
def model() -> LanguageModel:
    return LanguageModel(MODEL_PATH)


# The two best scores that the fastText library itself gives for each text.
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "He quietly entered the room and stared out the window.",
            [("en", 0.92947), ("es", 0.00968)],
        ),
        ("Le retour du héros", [("fr", 0.98396), ("de", 0.00552)]),
        ("Он тихо вошёл в комнату", [("ru", 0.99713), ("uk", 0.00076)]),
        ("เขาเปิดประตูช้าๆ", [("th", 0.99958), ("bn", 0.00034)]),
        ("12345", [("en", 0.1245), ("ca", 0.08595)]),
    ],
)
def test_scores_match_fasttext(
    model: LanguageModel, text: str, expected: list[tuple[str, float]]
) -> None:
    scores = model.scores(text)
    best = sorted(scores.items(), key=lambda item: -item[1])[:2]
    assert [code for code, _ in best] == [code for code, _ in expected]
    assert [score for _, score in best] == pytest.approx(
        [score for _, score in expected], abs=1e-5
    )


def test_every_language_is_scored(model: LanguageModel) -> None:
    scores = model.scores("Hello")
    assert len(scores) == 176
    assert all(0.0 <= score <= 1.0 for score in scores.values())


def test_lone_surrogates_do_not_crash(model: LanguageModel) -> None:
    assert model.scores("broken \ud800 text")


def test_other_files_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "other.bin"
    path.write_bytes(b"not a model at all")
    with pytest.raises(ValueError, match="not a fastText model"):
        LanguageModel(path)
