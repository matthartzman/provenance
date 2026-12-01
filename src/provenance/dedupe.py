"""Near-duplicate detection, so several versions of one document or email count once."""

from __future__ import annotations

import re
import zlib
from collections import Counter, defaultdict


def shingles(text: str, n: int = 5) -> set[int]:
    tokens = re.findall(r"[a-z0-9']+", text.lower())
    if len(tokens) <= n:
        return {zlib.crc32(" ".join(tokens).encode())}
    return {zlib.crc32(" ".join(tokens[i : i + n]).encode()) for i in range(len(tokens) - n + 1)}


class NearDuplicateIndex:
    """``seen(text)`` is True when the text overlaps an earlier one by at least ``threshold`` (Jaccard)."""

    def __init__(self, threshold: float = 0.8):
        self.threshold = threshold
        self._sets: list[int] = []  # sizes only
        self._postings: dict[int, list[int]] = defaultdict(list)

    def seen(self, text: str) -> bool:
        sh = shingles(text)
        overlap: Counter = Counter()
        for h in sh:
            for j in self._postings.get(h, ()):
                overlap[j] += 1
        for j, shared in overlap.items():
            if shared / (len(sh) + self._sets[j] - shared) >= self.threshold:
                return True
        idx = len(self._sets)
        self._sets.append(len(sh))
        for h in sh:
            self._postings[h].append(idx)
        return False
