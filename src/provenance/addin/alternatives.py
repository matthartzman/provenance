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

from .phrases import sentence_span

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


_BE = {"not": "", "isn't": "is ", "aren't": "are ", "wasn't": "was ", "weren't": "were "}
_PLAIN = "the same words, said plainly"


def _em_dash(matched: str, paragraph: Optional[str], start: Optional[int]) -> list[tuple[str, str]]:
    """One dash, the punctuation its sentence needs: commas round an aside, a colon before a short ending, a
    semicolon before a second clause."""
    if paragraph is None or start is None:
        return []
    end = start + len(matched)
    s, e = sentence_span(paragraph, start, end)
    dashes = [i for i, c in enumerate(paragraph[s:e], s) if c == "—"]
    if len(dashes) >= 2:
        mine = next((k for k, i in enumerate(dashes) if start <= i < end), 0)
        return [(", ", "an aside: commas set it off"), (" (" if mine % 2 == 0 else ") ", "or brackets round the aside"),
                ("; ", "or a semicolon")]
    if len(paragraph[end:e].split()) <= 5:
        return [(": ", "a short ending: a colon introduces it"), (", ", "or a comma"), ("; ", "or a semicolon")]
    return [("; ", "a second clause: a semicolon joins it"), (", ", "or a comma"), (": ", "or a colon")]


def _computed(matched: str, key: str, paragraph: Optional[str] = None, start: Optional[int] = None) -> list[tuple[str, str]]:
    """Rewrites of the marked words themselves, for the patterns a rule can undo; (text, why) pairs."""
    m = matched.strip()
    if key == "colon_lead_in":  # "note: The" -> "note. The"
        return [(re.sub(r":\s+", ". ", matched, count=1), "the same words, punctuated plainly")]
    if key == "markdown_emphasis":
        return [(matched.strip("*"), "the same words, punctuated plainly")]
    if key == "em_dash":
        return _em_dash(matched, paragraph, start)
    if key == "not_only_but_also" and (r := re.match(r"(?is)not only\s+(.+?)\s+but also$", m)):
        return [(f"{r[1]} and", _PLAIN), (f"both {r[1]} and", _PLAIN)]
    if key == "from_x_to_y" and (r := re.match(r"(?is)from (.+?) to (.+)$", m)):
        return [(f"{r[1]} and {r[2]}", _PLAIN), (f"both {r[1]} and {r[2]}", _PLAIN)]
    if key == "three_adjectives" and (r := re.match(r"(?is)(\w+), (\w+),? and (\w+)$", m)):
        a, b, c = r[1], r[2], r[3]
        return [(f"{a} and {b}", "two of the three are enough"), (f"{a} and {c}", "two of the three are enough"),
                (f"{b} and {c}", "two of the three are enough")]
    if key == "contrast_frame" and (r := re.match(
            r"(?is)(not|isn't|aren't|wasn't|weren't)\s+(?:just|merely|only|simply)\s+(.+?)\s*(?:[,;:—-]|but)\s*"
            r"(?:it's|it is|but|they're|they are|this is|that's)?$", m)):
        return [(f"{_BE[r[1].lower()]}more than {r[2]}:", "says what it is, without the contrast")]
    return []


def _case(alt: str, original: str) -> str:
    first = next((c for c in original if not c.isspace()), "")
    if first.isupper() and alt[:1].isalpha():
        return alt[0].upper() + alt[1:]
    if first.islower() and alt[:1].isalpha():
        return alt[0].lower() + alt[1:]
    return alt


def options_for(matched: str, key: str, alts: dict, grades: dict, n: int = 3,
                paragraph: Optional[str] = None, start: Optional[int] = None) -> list[dict]:
    """The best ``n`` replacements for one marked phrase: a rule's rewrite of the words themselves for a pattern it can
    undo, else the list (by the phrase, or by the matched text for a pattern); AI-heavy ones dropped, the author's own
    first."""
    computed = _computed(matched, key, paragraph, start)
    if computed:
        return [{"text": _case(t, matched), "grade": "rare", "own_per_10k": None, "ai_per_10k": None, "computed": True, "why": why}
                for t, why in computed[:n]]
    listed = alts.get(key.lower()) or alts.get(matched.strip().lower()) or []
    found = []
    for i, alt in enumerate(listed):
        g = grades.get(alt) or {"grade": "rare", "own_per_10k": None, "ai_per_10k": None}
        if g["grade"] == "ai":
            continue
        found.append((GRADE_ORDER[g["grade"]], -(g["own_per_10k"] or 0) if g["grade"] == "yours" else 0, i, alt, g))
    return [{"text": _case(alt, matched), **g} for *_, alt, g in sorted(found)[:n]]
