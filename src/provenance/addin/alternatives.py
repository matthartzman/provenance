"""Alternatives for a phrase hint, from an editable list, graded by how much each sounds like the author.

Grades come from counts in the same samples as the phrase hints (the author's own writing and the AI samples), per
10,000 words with half a hit added to each side; never from anyone's opinion. An alternative at least twice as common
in the AI samples is never offered. Only the counts are kept, never the texts.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import yaml

MIN_RATIO = 2.0  # this much more common in the AI samples, and the alternative is no way out
MIN_HITS = 3  # fewer than this in both samples together is too little to grade
GRADE_ORDER = {"yours": 0, "neutral": 1, "rare": 2}


def default_alternatives_path() -> Path:
    return Path(__file__).resolve().parents[3] / "data" / "alternatives.yaml"


def load_alternatives(path: Optional[Path] = None) -> dict[str, list[str]]:
    raw = yaml.safe_load(Path(path or default_alternatives_path()).read_text(encoding="utf-8")) or {}
    return {str(k).lower(): [str(a) for a in v] for k, v in raw.items() if v}


def _pattern(alt: str) -> re.Pattern:
    core = alt.strip() or alt
    left = r"\b" if core[:1].isalnum() else ""
    right = r"\b" if core[-1:].isalnum() else ""
    return re.compile(left + re.escape(core) + right, re.I)


def grade_alternatives(alts, own_texts: list[str], ai_texts: list[str]) -> dict[str, dict]:
    """alt -> {grade, own_per_10k, ai_per_10k}; grade is yours, neutral, rare or ai (never offered)."""
    own_words = max(1, sum(len(t.split()) for t in own_texts))
    ai_words = max(1, sum(len(t.split()) for t in ai_texts))
    out = {}
    for alt in dict.fromkeys(alts):
        rx = _pattern(alt)
        own = sum(len(rx.findall(t)) for t in own_texts)
        ai = sum(len(rx.findall(t)) for t in ai_texts)
        own_rate, ai_rate = own * 10000 / own_words, ai * 10000 / ai_words
        ratio = ((ai + 0.5) / ai_words) / ((own + 0.5) / own_words)
        if ratio >= MIN_RATIO and ai >= MIN_HITS:
            grade = "ai"
        elif own + ai < MIN_HITS:
            grade = "rare"
        elif own_rate >= ai_rate:
            grade = "yours"
        else:
            grade = "neutral"
        out[alt] = {"grade": grade, "own_per_10k": round(own_rate, 1), "ai_per_10k": round(ai_rate, 1)}
    return out


def _computed(matched: str, key: str) -> list[str]:
    if key == "colon_lead_in":  # "note: The" -> "note. The"
        return [re.sub(r":\s+", ". ", matched, count=1)]
    if key == "markdown_emphasis":
        return [matched.strip("*")]
    return []


def _case(alt: str, original: str) -> str:
    first = next((c for c in original if not c.isspace()), "")
    if first.isupper() and alt[:1].isalpha():
        return alt[0].upper() + alt[1:]
    if first.islower() and alt[:1].isalpha():
        return alt[0].lower() + alt[1:]
    return alt


def options_for(matched: str, key: str, alts: dict, grades: dict, n: int = 3) -> list[dict]:
    """The best ``n`` replacements for one marked phrase: from the list (by the phrase, or by the matched text for a
    pattern), or computed for the patterns a mechanical swap fixes; AI-heavy ones dropped, the author's own first."""
    computed = _computed(matched, key)
    if computed:
        return [{"text": c, "grade": "rare", "own_per_10k": None, "ai_per_10k": None, "computed": True} for c in computed]
    listed = alts.get(key.lower()) or alts.get(matched.strip().lower()) or []
    found = []
    for i, alt in enumerate(listed):
        g = grades.get(alt) or {"grade": "rare", "own_per_10k": None, "ai_per_10k": None}
        if g["grade"] == "ai":
            continue
        found.append((GRADE_ORDER[g["grade"]], -(g["own_per_10k"] or 0) if g["grade"] == "yours" else 0, i, alt, g))
    return [{"text": _case(alt, matched), **g} for *_, alt, g in sorted(found)[:n]]
