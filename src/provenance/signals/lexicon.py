"""Lexicon signal: how often a window uses stock AI phrasing and structures."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import yaml


@dataclass
class Lexicon:
    version: int
    phrases: dict[str, re.Pattern] = field(default_factory=dict)
    structures: dict[str, re.Pattern] = field(default_factory=dict)


def default_lexicon_path() -> Path:
    """data/lexicon.yaml at the repository root (found relative to this file)."""
    return Path(__file__).resolve().parents[3] / "data" / "lexicon.yaml"


def load_lexicon(path: Optional[str | Path] = None) -> Lexicon:
    path = Path(path) if path else default_lexicon_path()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    lex = Lexicon(version=int(raw.get("version", 0)))
    for category, phrases in (raw.get("phrases") or {}).items():
        phrases = sorted({p.lower() for p in phrases}, key=len, reverse=True)
        if phrases:
            lex.phrases[category] = re.compile(r"\b(?:" + "|".join(re.escape(p) for p in phrases) + r")\b", re.I)
    for name, pattern in (raw.get("structures") or {}).items():
        lex.structures[name] = re.compile(pattern, re.M)
    return lex


def lexicon_features(text: str, words: int, lex: Lexicon) -> dict[str, float]:
    """Hits per 1,000 words for each phrase category and structure, plus their total."""
    per = 1000.0 / max(words, 1)
    out: dict[str, float] = {}
    for category, rx in lex.phrases.items():
        out[category] = len(rx.findall(text)) * per
    for name, rx in lex.structures.items():
        out[name] = len(rx.findall(text)) * per
    out["total"] = sum(out.values())
    return out
