"""Pure-Python reader for fastText's compressed language identification model.

Runs ``lid.176.ftz`` with no dependencies, and gives the same scores as the
fastText library. It reads the shape of that one model: product-quantized
subword embeddings with a hierarchical softmax over the labels.
"""

from __future__ import annotations

import math
import re
import struct
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_MAGIC = 793712314
_VERSION = 12
_HIERARCHICAL_SOFTMAX = 1
_LABEL_PREFIX = "__label__"
_END_OF_TEXT = "</s>"
_CENTROIDS = 256

# fastText splits on these only, not on every Unicode space.
_SPACE = re.compile(r"[ \n\r\t\v\f\0]+")


class _Reader:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def unpack(self, fmt: str) -> tuple[Any, ...]:
        values = struct.unpack_from(f"<{fmt}", self._data, self._pos)
        self._pos += struct.calcsize(f"<{fmt}")
        return values

    def raw(self, size: int) -> bytes:
        start, self._pos = self._pos, self._pos + size
        return self._data[start : self._pos]

    def string(self) -> str:
        end = self._data.index(0, self._pos)
        value = self._data[self._pos : end].decode("utf-8", "replace")
        self._pos = end + 1
        return value

    def codebook(self) -> tuple[int, int, tuple[float, ...]]:
        dim, parts, part_size, _ = self.unpack("4i")
        return parts, part_size, self.unpack(f"{dim * _CENTROIDS}f")


class LanguageModel:
    """Scores a text against every language the model knows."""

    def __init__(self, path: Path) -> None:
        reader = _Reader(path.read_bytes())
        if reader.unpack("2i") != (_MAGIC, _VERSION):
            raise ValueError(f"{path.name} is not a fastText model")
        args = reader.unpack("12i")
        reader.unpack("d")
        self._dim, word_ngrams, loss = args[0], args[5], args[6]
        self._buckets, self._min_chars, self._max_chars = args[8:11]
        if loss != _HIERARCHICAL_SOFTMAX or word_ngrams != 1:
            raise ValueError(f"{path.name} is not a supported fastText model")

        entries, self._word_count, _ = reader.unpack("3i")
        _, kept_buckets = reader.unpack("2q")
        self._words: dict[str, int] = {}
        self._labels: list[str] = []
        label_counts: list[int] = []
        for index in range(entries):
            text = reader.string()
            count, is_label = reader.unpack("qb")
            if is_label:
                self._labels.append(text.removeprefix(_LABEL_PREFIX))
                label_counts.append(count)
            else:
                self._words[text] = index
        pairs = reader.unpack(f"{2 * kept_buckets}i")
        self._bucket_rows = dict(zip(pairs[::2], pairs[1::2], strict=True))

        if reader.unpack("2?") != (True, True):
            raise ValueError(f"{path.name} is not a quantized fastText model")
        rows, _ = reader.unpack("2q")
        self._codes = reader.raw(*reader.unpack("i"))
        self._parts, self._part_size, self._centroids = reader.codebook()
        self._norm_codes = reader.raw(rows)
        _, _, self._norms = reader.codebook()

        if reader.unpack("?") != (False,):
            raise ValueError(f"{path.name} has an unsupported output layer")
        nodes, width = reader.unpack("2q")
        self._output = [reader.unpack(f"{width}f") for _ in range(nodes)]
        self._children = _huffman_tree(label_counts)

    def scores(self, text: str) -> dict[str, float]:
        """The probability of each language, keyed by the model's own codes."""
        hidden = [0.0] * self._dim
        total = 0
        words = Counter(word for word in _SPACE.split(text) if word)
        words[_END_OF_TEXT] = 1
        for word, times in words.items():
            for row in self._rows(word):
                self._add_row(hidden, row, times)
                total += times
        return self._softmax([value / total for value in hidden]) if total else {}

    def _rows(self, word: str) -> list[int]:
        rows = [self._words[word]] if word in self._words else []
        if word == _END_OF_TEXT:
            return rows
        chars = [char.encode("utf-8", "surrogatepass") for char in f"<{word}>"]
        for start in range(len(chars)):
            digest = 2166136261
            for size, char in enumerate(chars[start : start + self._max_chars], 1):
                for byte in char:
                    # fastText hashes signed bytes, so the high ones are sign-extended.
                    signed = byte if byte < 128 else byte | 0xFFFFFF00
                    digest = ((digest ^ signed) * 16777619) & 0xFFFFFFFF
                if size >= self._min_chars:
                    row = self._bucket_rows.get(digest % self._buckets)
                    if row is not None:
                        rows.append(self._word_count + row)
        return rows

    def _add_row(self, hidden: list[float], row: int, times: int) -> None:
        scale = times * self._norms[self._norm_codes[row]]
        size = self._part_size
        for part in range(self._parts):
            code = self._codes[row * self._parts + part]
            centroid = (part * _CENTROIDS + code) * size
            for offset in range(size):
                hidden[part * size + offset] += (
                    scale * self._centroids[centroid + offset]
                )

    def _softmax(self, hidden: Sequence[float]) -> dict[str, float]:
        result: dict[str, float] = {}
        leaves = len(self._labels)
        stack = [(2 * leaves - 2, 0.0)]
        while stack:
            node, score = stack.pop()
            if node < leaves:
                result[self._labels[node]] = min(1.0, math.exp(score))
                continue
            weights = self._output[node - leaves]
            dot = sum(a * b for a, b in zip(weights, hidden, strict=True))
            right_share = 1 / (1 + math.exp(-dot))
            left, right = self._children[node - leaves]
            stack.append((left, score + math.log(1 - right_share + 1e-5)))
            stack.append((right, score + math.log(right_share + 1e-5)))
        return result


def _huffman_tree(counts: Sequence[int]) -> list[tuple[int, int]]:
    """The children of each inner node, built in fastText's order from label
    counts sorted from high to low."""
    leaves = len(counts)
    weights = [*counts, *[10**15] * (leaves - 1)]
    children: list[tuple[int, int]] = []
    leaf, node = leaves - 1, leaves
    for parent in range(leaves, 2 * leaves - 1):
        pair: list[int] = []
        for _ in range(2):
            if leaf >= 0 and weights[leaf] < weights[node]:
                pair.append(leaf)
                leaf -= 1
            else:
                pair.append(node)
                node += 1
        children.append((pair[0], pair[1]))
        weights[parent] = weights[pair[0]] + weights[pair[1]]
    return children
