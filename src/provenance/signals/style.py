"""Style signal: how far a window sits from the author's own baseline.

A :class:`StyleProfile` is fitted on windows of text the author is known to have
written. It stores, for each style feature, the baseline mean and spread; the distance
of a new window is the root-mean-square z-score across features (each z clipped at 5).
Only derived numbers are saved, never the baseline text.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

import numpy as np

FUNCTION_WORDS = (
    "the of and to a in that is was for it with as on be at by this not are but from or have an they which you "
    "were all there would their we has when who will more if so what its about into than them can only other "
    "some could these may then do any my now such our over most also because however while where how both each "
    "between through before after should must does did being"
).split()

_WORD = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?")
_PUNCT = {
    "comma": ",", "semicolon": ";", "colon": ":", "dash": "—–", "paren": "(", "quote": "\"“”",
    "question": "?", "exclaim": "!",
}
FEATURE_NAMES = (
    [f"fw_{w}" for w in FUNCTION_WORDS]
    + [f"{k}_rate" for k in _PUNCT]
    + ["sent_len_mean", "sent_len_sd", "word_len_mean", "long_word_frac", "mattr"]
)


def style_features(text: str, sentences: Sequence[str]) -> dict[str, float]:
    """Style features of one window. ``sentences`` are its sentences (from the segmenter)."""
    tokens = [t.lower().replace("’", "'") for t in _WORD.findall(text)]
    n = max(len(tokens), 1)
    counts: dict[str, int] = {}
    for t in tokens:
        counts[t] = counts.get(t, 0) + 1
    out = {f"fw_{w}": 100.0 * counts.get(w, 0) / n for w in FUNCTION_WORDS}
    for name, chars in _PUNCT.items():
        out[f"{name}_rate"] = 100.0 * sum(text.count(c) for c in chars) / n
    lens = np.array([len(_WORD.findall(s)) for s in sentences if _WORD.search(s)], dtype=float)
    out["sent_len_mean"] = float(lens.mean()) if len(lens) else 0.0
    out["sent_len_sd"] = float(lens.std(ddof=1)) if len(lens) > 1 else 0.0
    wl = np.array([len(t) for t in tokens], dtype=float) if tokens else np.zeros(1)
    out["word_len_mean"] = float(wl.mean())
    out["long_word_frac"] = float((wl >= 7).mean())
    span = 50
    if len(tokens) <= span:
        out["mattr"] = len(set(tokens)) / n
    else:
        out["mattr"] = float(np.mean([len(set(tokens[i : i + span])) / span for i in range(len(tokens) - span + 1)]))
    return out


@dataclass
class StyleProfile:
    names: list[str]
    mean: list[float]
    sd: list[float]
    n_windows: int

    @classmethod
    def fit(cls, feature_dicts: Sequence[dict[str, float]]) -> "StyleProfile":
        if len(feature_dicts) < 5:
            raise ValueError("a style profile needs at least 5 windows of the author's own writing")
        m = np.array([[f[name] for name in FEATURE_NAMES] for f in feature_dicts])
        return cls(list(FEATURE_NAMES), m.mean(axis=0).tolist(), m.std(axis=0, ddof=1).tolist(), len(feature_dicts))

    def distance(self, features: dict[str, float]) -> float:
        x = np.array([features[n] for n in self.names])
        mean, sd = np.array(self.mean), np.array(self.sd)
        spread = np.maximum(sd, np.maximum(0.25 * np.abs(mean), 1e-6))  # stops rare features dominating
        z = np.clip((x - mean) / spread, -5, 5)
        return float(np.sqrt(np.mean(z**2)))

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.__dict__), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "StyleProfile":
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))
