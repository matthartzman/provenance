"""Calibration: turn raw signals into calibrated scores, set the threshold from YOUR writing.

Pipeline
  1. Features for every calibration window: surprisal, lexicon rates and generic style numbers.
     (Distance from your style baseline is kept OUT of the classifier: other people's writing
     and AI text are both "far" from you, so it cannot separate them. It is reported beside the
     score instead.)
  2. A logistic regression separates human windows (yours, strata A/B/D, plus other people's,
     stratum E) from AI windows (unedited and lightly edited). Out-of-fold scores come from
     grouped cross-validation, so no document or mail year is scored by a model that saw it.
  3. Isotonic calibration turns those scores into probabilities.
  4. The default threshold is the lowest probability at which no more than 1% of YOUR held-out
     windows are flagged (never below 0.3).
  5. A two-state smoother (forward-backward) merges isolated flags into passages. A spliced-
     chapter test (your windows and AI windows in runs) measures passage-level F1.
Only derived numbers are saved: coefficients, calibration points, thresholds and metrics.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict, Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional, Sequence

import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import GroupKFold, StratifiedGroupKFold

from .segment import text_sentence_spans
from .signals.lexicon import Lexicon, lexicon_features
from .signals.style import FEATURE_NAMES as STYLE_ALL, StyleProfile, style_features
from .signals.surprisal import Scorer, surprisal_features

OWN = ("A", "B", "D")
SURP = ["nll_mean", "nll_token_sd", "nll_sentence_sd", "bino", "xent_mean"]
STYLE_USED = [
    "sent_len_mean", "sent_len_sd", "mattr", "word_len_mean", "long_word_frac",
    "comma_rate", "semicolon_rate", "colon_rate", "dash_rate", "paren_rate", "question_rate",
]
TARGET_FPR = 0.01
MODES = {"strict": 0.01, "balanced": 0.03, "sensitive": 0.05}  # share of YOUR windows each setting may flag
MIN_THRESHOLD = 0.3
MIN_HUMAN, MIN_AI = 30, 20
G_OWN = "false-flag rate on your own writing <= 1% (mail before 2022, mail 2022-24, and overall)"
G_LONG = "false-flag rate on long-form human prose (your documents and other people's) <= 1%"
G_UNEDITED = "recall on unedited AI text >= 85% (at the balanced setting)"
G_LIGHT = "recall on lightly edited AI text >= 60% (at the balanced setting)"
G_SPLICE = "passage-level F1 (spliced chapters, after smoothing) >= 0.80"
G_ECE = "calibration error (ECE) <= 0.05"
GATES = [G_OWN, G_UNEDITED, G_LIGHT, G_SPLICE, G_ECE]  # G_LONG is reported for information, not graded
MIN_LONGFORM_WINDOWS = 20

REASON = {
    "surp:bino": "two language models agree the text is unusually predictable",
    "surp:xent_mean": "the wording matches what a language model would expect",
    "surp:nll_mean": "the wording is unusually predictable",
    "surp:nll_token_sd": "predictability is unusually uniform",
    "surp:nll_sentence_sd": "very even rhythm from sentence to sentence",
}
# Style reasons say which way the passage differs: (when above the average, when below). A rule learned as "AI text
# uses fewer parentheses" makes a passage with none look AI-like, and the reason must say so, not "unusual".
DIRECTION = {
    "sty:sent_len_mean": ("long sentences", "short sentences"),
    "sty:sent_len_sd": ("sentence lengths vary widely", "sentence lengths are unusually even"),
    "sty:mattr": ("unusually varied wording", "limited word variety"),
    "sty:word_len_mean": ("long words", "short words"),
    "sty:long_word_frac": ("many long words", "few long words"),
    **{f"sty:{k}_rate": (f"many {v}", f"few or no {v}") for k, v in (
        ("comma", "commas"), ("semicolon", "semicolons"), ("colon", "colons"), ("dash", "dashes"), ("paren", "parentheses"),
        ("quote", "quotation marks"), ("question", "questions"), ("exclaim", "exclamation marks"))},
}


class CalibrationError(ValueError):
    """Not enough or not suitable calibration data."""


# ------------------------------------------------------------------ features


CACHE_LEXICON_SALT = 1  # fixed on purpose: only the language-model scores are cached, so lexicon edits never invalidate it


def cheap_features(text: str, lexicon: Lexicon) -> dict[str, Optional[float]]:
    """Style and lexicon numbers: pure text statistics, recomputed on every run (fast)."""
    spans = text_sentence_spans(text)
    sentences = [text[s:e] for s, e in spans]
    out: dict[str, Optional[float]] = {f"sty:{k}": v for k, v in style_features(text, sentences).items()}
    words = len(text.split())
    for k, v in lexicon_features(text, words, lexicon).items():
        out[f"lex:{k}"] = v
    return out


def extract_features(text: str, scorer: Optional[Scorer], lexicon: Lexicon) -> dict[str, Optional[float]]:
    """Every number the tool uses for one window, with prefixes surp:, lex:, sty:."""
    spans = text_sentence_spans(text)
    sentences = [text[s:e] for s, e in spans]
    out: dict[str, Optional[float]] = {}
    for k, v in style_features(text, sentences).items():
        out[f"sty:{k}"] = v
    words = len(text.split())
    for k, v in lexicon_features(text, words, lexicon).items():
        out[f"lex:{k}"] = v
    surp = surprisal_features(scorer.score(text), spans) if scorer else None
    for k in SURP:
        out[f"surp:{k}"] = surp[k] if surp else None
    return out


class FeatureCache:
    """Features keyed by a hash of (model, lexicon version, text); the text itself is never stored."""

    def __init__(self, path: Optional[str | Path], salt: str):
        self.path, self.salt = (Path(path) if path else None), salt
        self.data: dict[str, dict] = {}
        self._new: list[str] = []
        if self.path and self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    k, v = json.loads(line)
                    self.data[k] = v

    def key(self, text: str) -> str:
        return hashlib.sha256(f"{self.salt}|{text}".encode()).hexdigest()[:32]

    def get(self, text: str):
        return self.data.get(self.key(text))

    def put(self, text: str, feats: dict) -> None:
        k = self.key(text)
        if k not in self.data:
            self.data[k] = feats
            self._new.append(json.dumps([k, feats]))

    def save(self) -> None:
        if self.path and self._new:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write("\n".join(self._new) + "\n")
            self._new = []


# ------------------------------------------------------------------ model


def _sigmoid(x):
    return 1 / (1 + np.exp(-x))


def _calibration_curve(scores: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The isotonic staircase, with each step tilted up by at most one millionth so no two scores tie.

    A plain staircase gives many windows one probability; a threshold set at a share of your windows then has
    to skip a whole tie, so strict flagged fewer of them than it may and caught less AI text. The tilt orders
    windows by score inside a step. It must stay tiny: the passage smoother reads how extreme each probability
    is, and joining the middles of the steps instead (tried) pulled 0 and 1 inward and cut passage F1 from 0.84 to 0.76.
    """
    iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip").fit(scores, y)
    xt, yt = np.asarray(iso.X_thresholds_, dtype=float), np.asarray(iso.y_thresholds_, dtype=float)
    keep = np.r_[True, np.diff(xt) > 0]  # interp needs rising knots
    xt, yt = xt[keep], yt[keep]
    eps = 1e-6
    ramp = np.arange(len(yt)) / max(len(yt) - 1, 1)
    return xt, yt * (1 - eps) + eps * ramp


def _calibrate(curve: tuple[np.ndarray, np.ndarray], scores: np.ndarray) -> np.ndarray:
    return np.interp(scores, curve[0], curve[1])


def smooth(p: Sequence[float], threshold: float, stay: float = 0.8) -> np.ndarray:
    """Posterior probability that each window is AI, merging isolated flags into passages.

    Window probabilities are shifted so ``threshold`` maps to 0.5, then a two-state
    forward-backward pass (human or AI, staying put with probability ``stay``) runs along the chapter.
    """
    p = np.clip(np.asarray(p, dtype=float), 1e-4, 1 - 1e-4)
    if len(p) == 0:
        return p
    shift = math.log(threshold / (1 - threshold))
    e1 = _sigmoid(np.log(p / (1 - p)) - shift)
    emit = np.stack([1 - e1, e1], axis=1)
    trans = np.array([[stay, 1 - stay], [1 - stay, stay]])
    n = len(p)
    fwd, bwd = np.zeros((n, 2)), np.ones((n, 2))
    fwd[0] = 0.5 * emit[0]
    fwd[0] /= fwd[0].sum()
    for i in range(1, n):
        fwd[i] = (fwd[i - 1] @ trans) * emit[i]
        fwd[i] /= fwd[i].sum()
    for i in range(n - 2, -1, -1):
        bwd[i] = trans @ (emit[i + 1] * bwd[i + 1])
        bwd[i] /= bwd[i].sum()
    post = fwd * bwd
    return post[:, 1] / post.sum(axis=1)


@dataclass
class CalibratedModel:
    version: int
    surprisal_model: Optional[str]
    lexicon_version: int
    feature_names: list[str]
    impute: list[float]
    mean: list[float]
    scale: list[float]
    coef: list[float]
    intercept: float
    iso_x: list[float]
    iso_y: list[float]
    threshold: float
    stay: float = 0.8
    profile: Optional[dict] = None
    own_distance_q: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)
    gates: dict = field(default_factory=dict)
    counts: dict = field(default_factory=dict)
    created: str = ""
    window_words: int = 150
    thresholds: dict = field(default_factory=dict)  # strict / balanced / sensitive
    ai_ratio: dict = field(default_factory=dict)  # score -> how much more common that score is in AI text (ai_ratio_table)
    ai_files: list = field(default_factory=list)  # the AI sample files it was built from (names only), for recalibrate
    weighting: str = "generator"  # how AI generators were balanced in fitting (generator_weights); older files: generator

    def ratio_for(self, p: float) -> Optional[tuple[float, bool]]:
        """How many times more common a score of at least ``p`` is in AI text than in your own writing.

        Returns ``(ratio, floored)``; ``floored`` means so few of your own passages scored that high that the
        figure is a lower bound ("over N times"). None for calibrations made before the table existed.
        """
        if not self.ai_ratio:
            return None
        scores = self.ai_ratio["score"]
        i = max(0, int(np.searchsorted(scores, p, side="right")) - 1)
        return float(self.ai_ratio["ratio"][i]), bool(self.ai_ratio["floored"][i])

    def threshold_for(self, sensitivity: str) -> float:
        """The flagging threshold for a named setting; calibrations made before the settings existed only have one."""
        return float(self.thresholds.get(sensitivity, self.threshold))

    @property
    def gates_passed(self) -> bool:
        return bool(self.gates) and all(v is True for v in self.gates.values())

    def vector(self, feats: dict) -> np.ndarray:
        v = np.array([np.nan if feats.get(n) is None else feats[n] for n in self.feature_names], dtype=float)
        return np.where(np.isnan(v), np.array(self.impute), v)

    def logit(self, feats: dict) -> float:
        z = (self.vector(feats) - np.array(self.mean)) / np.array(self.scale)
        return float(z @ np.array(self.coef) + self.intercept)

    def probability(self, feats: dict) -> float:
        return float(np.interp(self.logit(feats), self.iso_x, self.iso_y))

    def reasons(self, feats: dict, top: int = 3) -> list[str]:
        z = (self.vector(feats) - np.array(self.mean)) / np.array(self.scale)
        contrib = z * np.array(self.coef)
        out = []
        for i in np.argsort(-contrib):
            if contrib[i] < 0.15 or len(out) >= top:
                break
            name = self.feature_names[i]
            if name.startswith("lex:"):
                out.append(f"stock phrasing or structure ({name[4:].replace('_', ' ')})")
            elif name in REASON:
                out.append(REASON[name])
            elif name in DIRECTION:
                out.append(f"{DIRECTION[name][0 if z[i] > 0 else 1]}, as in AI text")
            else:
                out.append(f"unusual {name.split(':')[1].replace('_', ' ')}")
        return out

    def style_distance(self, feats: dict) -> Optional[float]:
        if not self.profile:
            return None
        return StyleProfile(**self.profile).distance({k[4:]: v for k, v in feats.items() if k.startswith("sty:")})

    def style_percentile(self, distance: Optional[float]) -> Optional[str]:
        """Where a window's distance from your style falls among your own held-out windows."""
        if distance is None or not self.own_distance_q:
            return None
        q = self.own_distance_q
        return "beyond 99% of your own writing" if distance > q["99"] else (
            "beyond 95% of your own writing" if distance > q["95"] else (
                "beyond 90% of your own writing" if distance > q["90"] else "within your usual range"))

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=1), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: str | Path) -> "CalibratedModel":
        return cls(**json.loads(Path(path).read_text(encoding="utf-8")))


# ------------------------------------------------------------------ fitting


@dataclass
class Row:
    stratum: str
    group: str
    label: Optional[int]  # 0 human, 1 AI (trained); None = scored but not trained on (heavily edited AI)
    edit_level: str
    model: str
    feats: dict
    register: str = ""
    role: str = ""  # "test": your own text of uncertain origin; scored and reported, never trained on
    snippet: str = ""  # first characters of the window, for the local held-out report only; never saved in the model
    files: tuple = ()  # the calibration files an AI window came from (names only), for comparing calibrations fairly


def _names(rows: Sequence[Row]) -> list[str]:
    names = [f"surp:{k}" for k in SURP if any(r.feats.get(f"surp:{k}") is not None for r in rows)]
    lex = sorted(k for k in rows[0].feats if k.startswith("lex:") and k != "lex:total")
    return names + lex + [f"sty:{k}" for k in STYLE_USED]


def _matrix(rows, names, impute=None):
    X = np.array([[np.nan if r.feats.get(n) is None else r.feats[n] for n in names] for r in rows], dtype=float)
    if impute is None:
        impute = np.nanmedian(np.where(np.isfinite(X), X, np.nan), axis=0)
        impute = np.where(np.isnan(impute), 0.0, impute)
    return np.where(np.isnan(X), impute, X), impute


def family_of(model: str) -> str:
    """Who made a generator: the hosted assistants by maker, every model run locally as one family."""
    m = (model or "").lower()
    for family, marks in (("claude", ("claude",)), ("openai", ("chatgpt", "gpt", "openai")), ("google", ("gemini",)),
                          ("perplexity", ("perplexity",))):
        if any(x in m for x in marks):
            return family
    return "local"


def generator_weights(y, models, by: str = "generator") -> np.ndarray:
    """Weights that let every AI generator count equally, however many windows it has.

    Without this, the many windows from small local models drown out the few from ChatGPT, Claude or Gemini.
    ``by="family"``: every maker counts equally instead, its models sharing its part equally, so three Claude models do
    not outweigh ChatGPT three to one. AI windows share the same total weight as before; human windows stay at 1.
    """
    w = np.ones(len(y))
    if models is None:
        return w
    pos = np.asarray(y) == 1
    names = [m if m else "(unknown)" for m in np.asarray(models)[pos]]
    counts = Counter(names)
    if len(counts) < 2:
        return w
    if by == "family":
        per_family = Counter(family_of(n) for n in counts)  # how many models each family has
        raw = np.array([1.0 / (per_family[family_of(n)] * counts[n]) for n in names])
    else:
        raw = np.array([1.0 / counts[n] for n in names])
    w[pos] = raw * (pos.sum() / raw.sum())
    return w


def _fit(X, y, models=None, by: str = "generator"):
    mean, scale = X.mean(axis=0), X.std(axis=0)
    scale = np.where(scale < 1e-9, 1.0, scale)
    lr = LogisticRegression(C=0.5, class_weight="balanced", max_iter=2000)
    lr.fit((X - mean) / scale, y, sample_weight=generator_weights(y, models, by))
    return mean, scale, lr


def wilson_upper(k: int, n: int, z: float = 1.96) -> float:
    if n == 0:
        return 1.0
    p = k / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (centre + margin) / (1 + z * z / n)


def expected_calibration_error(p: np.ndarray, y: np.ndarray, bins: int = 10) -> float:
    ece, n = 0.0, len(p)
    edges = np.linspace(0, 1, bins + 1)
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (p >= lo) & ((p < hi) | (hi == 1.0) & (p <= hi))
        if m.any():
            ece += m.sum() / n * abs(p[m].mean() - y[m].mean())
    return float(ece)


def ai_ratio_table(p_own: np.ndarray, p_ai: np.ndarray, floor: int = 5) -> dict:
    """For score steps 0.00, 0.05 ... 1.00: (share of AI windows at or above the step) / (share of your own).

    Fewer than ``floor`` own windows at a step count as ``floor``, so a thin tail never gives an inflated or
    infinite figure; those steps are marked ``floored``. The ratio never falls as the score rises.
    """
    p_own, p_ai = np.asarray(p_own, dtype=float), np.asarray(p_ai, dtype=float)
    scores = [round(0.05 * k, 2) for k in range(21)]
    ratios, floored = [], []
    for s in scores:
        k_ai, k_own = int((p_ai >= s).sum()), int((p_own >= s).sum())
        floored.append(k_own < floor)
        ratios.append((k_ai / max(len(p_ai), 1)) / (max(k_own, floor) / max(len(p_own), 1)))
    ratios = np.maximum.accumulate(np.array(ratios))
    return {"score": scores, "ratio": [round(float(r), 1) for r in ratios], "floored": floored}


def window_flags(p: Sequence[float], threshold: float, stay: float = 0.8) -> np.ndarray:
    """Windows to flag: every window above the threshold, plus neighbours the smoother joins into a passage.

    The smoother may add flags but never removes one: the false-flag budget each setting promises is measured
    on windows before smoothing, and a lone AI paragraph in a chapter of your own writing is a lone high window.
    """
    p = np.asarray(p, dtype=float)
    return (p > threshold) | (smooth(p, threshold, stay) >= 0.5)


def splice_f1(p_h: np.ndarray, p_a: np.ndarray, threshold: float, stay: float, reps: int = 200, seed: int = 0):
    """F1 for finding AI passages in synthetic chapters made of runs of held-out human and AI windows."""
    rng = np.random.default_rng(seed)
    raw, sm = [], []
    for _ in range(reps):
        seq, truth, cls = [], [], int(rng.integers(2))
        while len(seq) < 40:
            run = int(rng.integers(2, 7))
            pool = p_a if cls else p_h
            seq += list(rng.choice(pool, size=run))
            truth += [cls] * run
            cls = 1 - cls
        seq, truth = np.array(seq), np.array(truth)
        for flags, store in ((seq > threshold, raw), (window_flags(seq, threshold, stay), sm)):
            tp, fp, fn = (flags & (truth == 1)).sum(), (flags & (truth == 0)).sum(), (~flags & (truth == 1)).sum()
            store.append(2 * tp / (2 * tp + fp + fn) if tp else 0.0)
    return float(np.mean(raw)), float(np.mean(sm))


def build_rows(own, other, ai, scorer, lexicon, cache: Optional[FeatureCache] = None, progress=None, test=()) -> list[Row]:
    todo = [(s, "own") for s in own] + [(s, "other") for s in other] + [(s, "ai") for s in ai] + [(s, "test") for s in test]
    rows = []
    for i, (s, kind) in enumerate(todo):
        feats = cache.get(s.text) if cache else None
        if feats is not None:
            # only the language-model scores come from the cache; style and lexicon numbers are always fresh
            feats = {**{k: v for k, v in feats.items() if k.startswith("surp:")}, **cheap_features(s.text, lexicon)}
        if feats is None:
            feats = extract_features(s.text, scorer, lexicon)
            if cache:
                cache.put(s.text, feats)
                if len(cache._new) >= 25:
                    cache.save()  # an interrupted run keeps what it has scored
        level = s.meta.get("edit_level", "") if kind == "ai" else ""
        label = None if kind == "test" else (0 if kind != "ai" else (1 if level in ("unedited", "light") else None))
        rows.append(Row(s.stratum, s.source_id, label, level, s.meta.get("model", "") if kind == "ai" else "", feats, s.meta.get("register", "") if kind == "ai" else "", "test" if kind == "test" else "", " ".join(s.text.split())[:160],
                        tuple(s.meta.get("files", ())) if kind == "ai" else ()))
        if progress:
            progress(i + 1, len(todo))
    if cache:
        cache.save()
    return rows


def held_out_summary(oof, fold, k, y, strata, own_mask, models, levels, stay: float = 0.8, seed: int = 0) -> dict:
    """The figures a calibration is judged on, from held-out scores on given folds, in the shape of
    ``recalibrate.summary``. Two calibrations scored on the same folds can then be compared on the same windows."""
    p = _calibrate(_calibration_curve(oof, y), oof)
    p_cf = np.zeros(len(y))
    for fi in range(k):
        te = fold == fi
        p_cf[te] = _calibrate(_calibration_curve(oof[~te], y[~te]), oof[te])
    own_p = np.sort(p[own_mask])[::-1]
    threshold = max(float(own_p[int(TARGET_FPR * len(own_p))]), MIN_THRESHOLD)

    def flags(rate: float) -> np.ndarray:
        fl = np.zeros(len(y), dtype=bool)
        for fi in range(k):
            te, rest = fold == fi, own_mask & (fold != fi)
            if rest.sum() >= 10:
                srt = np.sort(p_cf[rest])[::-1]
                t_f = max(float(srt[int(rate * len(srt))]), MIN_THRESHOLD)
            else:
                t_f = max(float(own_p[int(rate * len(own_p))]), MIN_THRESHOLD)
            fl[te] = p_cf[te] > t_f
        return fl

    flag_cf, modes = flags(TARGET_FPR), {name: flags(rate) for name, rate in MODES.items()}
    own_rates = [float(flag_cf[m].mean()) for m in ((strata == "A") & (y == 0), (strata == "B") & (y == 0), own_mask) if m.sum()]
    bal, ai = modes["balanced"], y == 1
    rb = {lv: float(bal[m].mean()) for lv, m in levels.items() if m.any()}
    ece = expected_calibration_error(p_cf, y)
    sm_f1 = splice_f1(p_cf[own_mask], p_cf[ai], threshold, stay, seed=seed)[1]
    gates = {G_OWN: bool(all(r <= TARGET_FPR for r in own_rates)) if own_rates else None,
             G_UNEDITED: bool(rb["unedited"] >= 0.85) if "unedited" in rb else None,
             G_LIGHT: bool(rb["light"] >= 0.60) if "light" in rb else None,
             G_SPLICE: bool(sm_f1 >= 0.80), G_ECE: bool(ece <= 0.05)}
    return {"gates": gates, "passed": sum(v is True for v in gates.values()), "total": sum(v is not None for v in gates.values()),
            "recall": rb.get("unedited"), "recall_strict": float(modes["strict"][ai].mean()),
            "own_strict": float(modes["strict"][own_mask].mean()), "ece": ece, "splice_f1": sm_f1, "ai_windows": int(ai.sum()),
            "by_source": {n: float(bal[(models == n) & ai].mean()) for n in sorted({x for x in models[ai] if x})}}


def fit_and_evaluate(
    rows: list[Row], surprisal_model: Optional[str], lexicon_version: int, folds: int = 5, seed: int = 0, stay: float = 0.8,
    window_words: int = 150, baseline_files: Optional[set] = None, weighting: str = "generator",
    baseline_weighting: Optional[str] = None,
) -> CalibratedModel:
    """``baseline_files``: the AI files the installed calibration was built from. Then a second model is trained on the
    same folds from only those windows (and the same human ones) and both are scored on the same held-out windows, so
    ``metrics["paired"]`` compares them on equal terms: the old figures were measured on a different, easier set.
    ``weighting``: how AI generators are balanced (see ``generator_weights``); the installed side is fitted with
    ``baseline_weighting``, the way the installed calibration was (the same as ``weighting`` when not given)."""
    baseline_weighting = baseline_weighting or weighting
    trained = [r for r in rows if r.label is not None]
    y = np.array([r.label for r in trained])
    if (y == 0).sum() < MIN_HUMAN or (y == 1).sum() < MIN_AI:
        raise CalibrationError(
            f"need at least {MIN_HUMAN} human and {MIN_AI} AI windows to calibrate "
            f"(have {(y == 0).sum()} and {(y == 1).sum()}); run `provenance sources` to see what is missing"
        )
    names = _names(trained)
    X, impute = _matrix(trained, names)
    models = np.array([r.model for r in trained])
    groups = np.array([f"{r.stratum}:{r.group}" for r in trained])
    n_groups = len(set(groups))
    k = min(folds, n_groups, int((y == 1).sum()), int((y == 0).sum()))
    if k < 2:
        raise CalibrationError("need at least two separate sources to cross-validate")

    oof = np.zeros(len(y))
    fold = np.zeros(len(y), dtype=int)
    base_ok = None if baseline_files is None else np.array(
        [r.label == 0 or (bool(r.files) and set(r.files) <= baseline_files) for r in trained])
    oof_base = np.zeros(len(y))
    for fi, (tr, te) in enumerate(StratifiedGroupKFold(n_splits=k, shuffle=True, random_state=seed).split(X, y, groups)):
        mean, scale, lr = _fit(X[tr], y[tr], models[tr], weighting)
        oof[te] = lr.decision_function((X[te] - mean) / scale)
        fold[te] = fi
        if base_ok is not None:
            b = tr[base_ok[tr]]
            mean, scale, lr = _fit(X[b], y[b], models[b], baseline_weighting)
            oof_base[te] = lr.decision_function((X[te] - mean) / scale)
    iso = _calibration_curve(oof, y)
    p = _calibrate(iso, oof)  # used only to set the deployed threshold
    # Honest evaluation: each fold's probabilities come from a calibration fitted on the OTHER folds.
    p_cf = np.zeros(len(y))
    for fi in range(k):
        te = fold == fi
        p_cf[te] = _calibrate(_calibration_curve(oof[~te], y[~te]), oof[te])

    strata = np.array([r.stratum for r in trained])
    own_mask = np.isin(strata, OWN) & (y == 0)
    if own_mask.sum() < 10:
        raise CalibrationError("need at least 10 windows of your own writing to set the threshold")
    own_p = np.sort(p[own_mask])[::-1]
    allowed = int(TARGET_FPR * len(own_p))
    threshold = max(float(own_p[allowed]), MIN_THRESHOLD)
    thresholds = {name: max(float(own_p[int(rate * len(own_p))]), MIN_THRESHOLD) for name, rate in MODES.items()}

    # ... and each fold's threshold is set from the own windows of the other folds, then applied to the held-out fold,
    # so the reported false-flag rates are not the same windows that chose the threshold.
    flag_cf = np.zeros(len(y), dtype=bool)
    for fi in range(k):
        te = fold == fi
        rest = own_mask & ~te
        if rest.sum() >= 10:
            srt = np.sort(p_cf[rest])[::-1]
            t_f = max(float(srt[int(TARGET_FPR * len(srt))]), MIN_THRESHOLD)
        else:
            t_f = threshold
        flag_cf[te] = p_cf[te] > t_f

    mode_flags = {}
    for name, rate in MODES.items():  # the same honest held-out procedure, for each setting
        fl = np.zeros(len(y), dtype=bool)
        for fi in range(k):
            te = fold == fi
            rest = own_mask & ~te
            if rest.sum() >= 10:
                srt = np.sort(p_cf[rest])[::-1]
                t_f = max(float(srt[int(rate * len(srt))]), MIN_THRESHOLD)
            else:
                t_f = thresholds[name]
            fl[te] = p_cf[te] > t_f
        mode_flags[name] = fl

    metrics: dict = {"folds": k, "evaluation": "held-out folds: thresholds and calibration are fitted on other folds"}
    fpr = {}
    longform_mask = np.isin(strata, ("D", "E"))
    for label, mask in [("A", strata == "A"), ("B", strata == "B"), ("D", strata == "D"), ("E", strata == "E"), ("longform", longform_mask), ("own", own_mask)]:
        m = mask & (y == 0)
        if m.sum():
            flagged = int(flag_cf[m].sum())
            fpr[label] = {"windows": int(m.sum()), "flagged": flagged, "rate": float(flagged / m.sum()), "upper95": wilson_upper(flagged, int(m.sum()))}
    metrics["false_flags"] = fpr
    ai_levels = {lv: np.array([r.edit_level == lv for r in trained]) & (y == 1) for lv in ("unedited", "light")}
    final_mean, final_scale, final_lr = _fit(X, y, models, weighting)
    metrics["modes"] = {
        name: {
            "threshold": thresholds[name],
            "own_false_flag_rate": float(fl[own_mask].mean()),
            "recall": float(fl[y == 1].mean()),
            "by_generator": {n: float(fl[(models == n) & (y == 1)].mean()) for n in sorted({x for x in models[y == 1] if x})},
        }
        for name, fl in mode_flags.items()
    }
    metrics["recall"] = {
        lv: {"windows": int(m.sum()), "rate": float(flag_cf[m].mean())} for lv, m in ai_levels.items() if m.any()
    }
    by_model = {}
    for name in sorted({x for x in models[y == 1] if x}):
        m = (models == name) & (y == 1)
        by_model[name] = {"windows": int(m.sum()), "rate": float(flag_cf[m].mean())}
    if by_model:
        metrics["recall_by_generator"] = by_model
    registers = np.array([r.register for r in trained])
    by_register = {}
    for name, sel in (("email", np.array(["email" in x for x in registers])), ("formal", np.array([bool(x) and "email" not in x for x in registers]))):
        m = sel & (y == 1)
        if m.sum():
            by_register[name] = {"windows": int(m.sum()), "rate": float(flag_cf[m].mean())}
    if by_register:
        metrics["recall_by_register"] = by_register
    heavy = [r for r in rows if r.label is None and r.role != "test"]
    if heavy:
        Xh, _ = _matrix(heavy, names, impute)
        ph = _calibrate(iso, final_lr.decision_function((Xh - final_mean) / final_scale))
        metrics["recall"]["heavy"] = {"windows": len(heavy), "rate": float((ph > threshold).mean())}
    # what recall would be if you accepted more false flags on your own writing (held-out probabilities)
    own_sorted = np.sort(p_cf[own_mask])
    tradeoff = {}
    for rate in (0.01, 0.02, 0.03, 0.04, 0.05, 0.10):
        thr = float(own_sorted[min(int((1 - rate) * len(own_sorted)), len(own_sorted) - 1)])
        tradeoff[f"{rate:.0%}"] = {
            "threshold": thr,
            "recall": float((p_cf[y == 1] > thr).mean()),
            "by_generator": {n: float((p_cf[(models == n) & (y == 1)] > thr).mean()) for n in sorted({x for x in models[y == 1] if x})},
        }
    metrics["recall_tradeoff"] = tradeoff
    metrics["auroc"] = {"all": float(roc_auc_score(y, oof))}
    for label, mask in (("own_vs_ai", own_mask), ("other_vs_ai", strata == "E")):
        sel = (mask & (y == 0)) | (y == 1)
        if (mask & (y == 0)).any():
            metrics["auroc"][label] = float(roc_auc_score(y[sel], oof[sel]))
    metrics["ece"] = expected_calibration_error(p_cf, y)
    raw_f1, sm_f1 = splice_f1(p_cf[own_mask], p_cf[y == 1], threshold, stay, seed=seed)
    metrics["splice_f1"] = {"unsmoothed": raw_f1, "smoothed": sm_f1}

    # a generator the model never saw: train without its windows, rank them against everyone's held-out human windows
    lomo = {}
    for gen in sorted({r.model for r in trained if r.label == 1 and r.model}):
        held = np.array([r.model == gen for r in trained]) & (y == 1)
        if held.sum() < 3 or (held.sum() == (y == 1).sum()):
            continue
        mean, scale, lr = _fit(X[~held], y[~held], models[~held], weighting)
        s_gen = lr.decision_function((X[held] - mean) / scale)
        lomo[gen] = float(roc_auc_score(np.r_[np.zeros(int((y == 0).sum())), np.ones(int(held.sum()))], np.r_[oof[y == 0], s_gen]))
    if lomo:
        metrics["auroc_unseen_generator"] = lomo

    # sources that look unlike the rest of your writing
    flagged_sources = []
    by_group: dict[str, list[float]] = defaultdict(list)
    for g, fl, own in zip(groups, flag_cf, own_mask):
        if own:
            by_group[g].append(float(fl))
    for g, ps in by_group.items():
        share = float(np.mean(ps))
        if len(ps) >= 3 and share >= 0.3:
            flagged_sources.append({"source": g, "windows": len(ps), "flagged_share": round(share, 2)})
    metrics["confirm_authorship"] = flagged_sources

    # your style profile, cross-fitted so the distance percentiles are honest
    own_rows = [r for r, m in zip(trained, own_mask) if m]
    own_style = [{n: r.feats[f"sty:{n}"] for n in STYLE_ALL} for r in own_rows]
    own_groups = [f"{r.stratum}:{r.group}" for r in own_rows]
    profile, q = None, {}
    if len(own_style) >= 10:
        profile = StyleProfile.fit(own_style)
        if len(set(own_groups)) >= 2:
            dist = []
            splitter = GroupKFold(n_splits=min(k, len(set(own_groups))))
            for tr, te in splitter.split(np.zeros(len(own_style)), groups=own_groups):
                if len(tr) >= 5:
                    prof = StyleProfile.fit([own_style[i] for i in tr])
                    dist += [prof.distance(own_style[i]) for i in te]
            if dist:
                q = {str(c): float(np.percentile(dist, c)) for c in (50, 90, 95, 99)}

    # the recall gates are judged at the balanced setting; the own-writing gate stays at strict (1%)
    bal = mode_flags["balanced"]
    metrics["recall_balanced"] = {lv: {"windows": int(m.sum()), "rate": float(bal[m].mean())} for lv, m in ai_levels.items() if m.any()}
    lf_mask = longform_mask & (y == 0)
    if lf_mask.sum():
        metrics["informational"] = {
            "longform_false_flags": {
                "windows": int(lf_mask.sum()),
                "strict": float(mode_flags["strict"][lf_mask].mean()),
                "balanced": float(bal[lf_mask].mean()),
            }
        }

    if base_ok is not None:
        args = (fold, k, y, strata, own_mask, models, ai_levels)
        installed = held_out_summary(oof_base, *args, stay=stay, seed=seed)
        installed["ai_windows"] = int((base_ok & (y == 1)).sum())
        metrics["paired"] = {"candidate": held_out_summary(oof, *args, stay=stay, seed=seed), "installed": installed}

    gates: dict[str, Optional[bool]] = {}
    own_ok = [fpr[x]["rate"] <= TARGET_FPR for x in ("A", "B", "own") if x in fpr]
    gates[G_OWN] = bool(all(own_ok)) if own_ok else None
    rb = metrics["recall_balanced"]
    gates[G_UNEDITED] = bool(rb["unedited"]["rate"] >= 0.85) if "unedited" in rb else None
    gates[G_LIGHT] = bool(rb["light"]["rate"] >= 0.60) if "light" in rb else None
    gates[G_SPLICE] = bool(sm_f1 >= 0.80)
    gates[G_ECE] = bool(metrics["ece"] <= 0.05)

    counts: dict[str, int] = defaultdict(int)
    for r in rows:
        counts[r.stratum] += 1
    test_rows = [r for r in rows if r.role == "test"]
    held_out = []
    if test_rows:
        Xt, _ = _matrix(test_rows, names, impute)
        pt = _calibrate(iso, final_lr.decision_function((Xt - final_mean) / final_scale))
        shares: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for r, pi in zip(test_rows, pt):
            shares[r.stratum][0] += 1
            if pi > threshold:
                shares[r.stratum][1] += 1
                held_out.append({"kind": "test window flagged", "stratum": r.stratum, "source": r.group, "probability": round(float(pi), 3), "detail": "your text of uncertain origin", "snippet": r.snippet})
        metrics["unlabelled"] = {k: {"windows": n, "flagged": f, "share": f / n} for k, (n, f) in shares.items()}
    for r, pi, fl in zip(trained, p_cf, flag_cf):
        if r.label == 0 and fl:
            held_out.append({"kind": "human window flagged", "stratum": r.stratum, "source": r.group, "probability": round(float(pi), 3), "detail": "", "snippet": r.snippet})
        elif r.label == 1 and not fl:
            held_out.append({"kind": "AI window missed", "stratum": r.stratum, "source": r.group, "probability": round(float(pi), 3), "detail": f"{r.model} / {r.edit_level} / {r.register}", "snippet": r.snippet})
    held_out.sort(key=lambda d: (d["kind"], -d["probability"]))
    cal = CalibratedModel(
        version=1,
        surprisal_model=surprisal_model,
        lexicon_version=lexicon_version,
        window_words=window_words,
        feature_names=names,
        impute=impute.tolist(),
        mean=final_mean.tolist(),
        scale=final_scale.tolist(),
        coef=final_lr.coef_[0].tolist(),
        intercept=float(final_lr.intercept_[0]),
        iso_x=[float(v) for v in iso[0]],
        iso_y=[float(v) for v in iso[1]],
        threshold=threshold,
        thresholds=thresholds,
        ai_ratio=ai_ratio_table(p_cf[own_mask], p_cf[y == 1]),
        stay=stay,
        profile=asdict(profile) if profile else None,
        own_distance_q=q,
        metrics=metrics,
        gates=gates,
        counts=dict(counts),
        created=datetime.now().isoformat(timespec="seconds"),
        ai_files=sorted({f for r in trained if r.label == 1 for f in r.files}),
        weighting=weighting,
    )
    cal.held_out = held_out  # not a dataclass field: it holds text snippets, so it is never saved with the model
    return cal


def cap_samples(samples: list, cap: Optional[int], seed: int = 0) -> list:
    """At most ``cap`` samples per stratum, drawn evenly across sources (same seed, same draw)."""
    if not cap:
        return samples
    import random

    rng = random.Random(seed)
    out = []
    for stratum in sorted({s.stratum for s in samples}):
        group = [s for s in samples if s.stratum == stratum]
        if len(group) <= cap:
            out += group
            continue
        by_source: dict[str, list] = defaultdict(list)
        for s in group:
            by_source[s.source_id].append(s)
        for v in by_source.values():
            rng.shuffle(v)
        picked = []
        order = list(by_source.values())
        while len(picked) < cap:  # one from each source in turn, so no source dominates
            rng.shuffle(order)  # a random order each round: otherwise the last sources are always the ones cut
            for v in order:
                if v and len(picked) < cap:
                    picked.append(v.pop())
        out += picked
    return out
