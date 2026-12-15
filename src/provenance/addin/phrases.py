"""Phrase hints: stock AI phrasing from the lexicon, marked in the text where it is clearly rarer in your writing.

A phrase is a hint, not a finding: business writers use many of these. So each phrase is counted in the author's
own writing and in the AI samples, and only phrases at least ``MIN_RATIO`` times as common (per word) in the AI
samples, and used by the author less than once per 10,000 words, are marked. Only the counts are kept, never the texts.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

import yaml

from ..signals.lexicon import default_lexicon_path

MIN_RATIO = 2.0
MIN_AI_HITS = 3  # fewer than this in the AI samples is too little to say anything
MAX_OWN_PER_10K = 1.0  # a phrase you use more often than this is a habit of yours: never marked, however often AI uses it

STRUCTURE_LABELS = {
    "contrast_frame": '"not just X, but Y" framing',
    "triplet_series": "a list of three",
    "em_dash": "an em dash",
    "opener_transition": 'a sentence opening with "Moreover," or similar',
    "question_answered": "a question the writer answers at once",
    "colon_lead_in": "a colon lead-in",
    "numbered_item": "a numbered list item",
    "bullet_item": "a bulleted list item",
    "markdown_emphasis": "chat-style **bold** markers",
    "template_placeholder": "a [Placeholder] left in",
    "by_doing_can": '"By doing X, ... can Y" framing',
    "not_only_but_also": '"not only X, but also Y" framing',
    "three_adjectives": "three adjectives in a row",
    "from_x_to_y": '"from X to Y" sweep',
    "whether_or": '"whether X or Y" framing',
    "while_opening": 'a sentence opening with "While X,"',
    "although_opening": 'a sentence opening with "Although X,"',
    "this_opening": 'a sentence opening with "This"',
    "it_is_opening": 'a sentence opening with "It is"',
}


SYMBOL_KEYS = {"em_dash", "colon_lead_in", "markdown_emphasis", "numbered_item", "bullet_item", "template_placeholder"}


def hint_kind(key: str) -> str:
    """Which of the four hint checks a marked phrase belongs to: a symbol or formatting mark, a sentence pattern, a
    single word, or a longer phrase."""
    if key in SYMBOL_KEYS:
        return "symbols"
    if key in STRUCTURE_LABELS:
        return "patterns"
    return "phrases" if any(c.isspace() for c in key) else "words"


def phrase_patterns(path: Optional[Path] = None) -> dict[str, tuple[str, re.Pattern]]:
    """Every lexicon phrase and structure on its own: key -> (plain label, pattern)."""
    raw = yaml.safe_load(Path(path or default_lexicon_path()).read_text(encoding="utf-8")) or {}
    out: dict[str, tuple[str, re.Pattern]] = {}
    for phrases in (raw.get("phrases") or {}).values():
        for p in phrases:
            p = p.lower()
            out[p] = (p, re.compile(r"\b" + re.escape(p) + r"\b", re.I))
    for name, pattern in (raw.get("structures") or {}).items():
        out[name] = (STRUCTURE_LABELS.get(name, name.replace("_", " ")), re.compile(pattern, re.M))
    return out


def phrase_table(own_texts: list[str], ai_texts: list[str], patterns: dict, min_ratio: float = MIN_RATIO, min_ai_hits: int = MIN_AI_HITS,
                 max_own_per_10k: float = MAX_OWN_PER_10K) -> dict[str, dict]:
    """The phrases worth marking: key -> {label, ratio, own_hits, ai_hits}. Ratio compares hits per word, with half
    a hit added to each side so a phrase you never used gets a finite figure."""
    own_words = max(1, sum(len(t.split()) for t in own_texts))
    ai_words = max(1, sum(len(t.split()) for t in ai_texts))
    table = {}
    for key, (label, rx) in patterns.items():
        ai_hits = sum(len(rx.findall(t)) for t in ai_texts)
        if ai_hits < min_ai_hits:
            continue
        own_hits = sum(len(rx.findall(t)) for t in own_texts)
        if own_hits * 10000 / own_words > max_own_per_10k:
            continue
        ratio = ((ai_hits + 0.5) / ai_words) / ((own_hits + 0.5) / own_words)
        if ratio >= min_ratio:
            table[key] = {"label": label, "ratio": round(ratio, 1), "own_hits": own_hits, "ai_hits": ai_hits}
    return table


def find_phrases(text: str, patterns: dict, table: dict) -> list[dict]:
    """Marked phrases in one paragraph, in order, never overlapping (the longer one wins where two start together)."""
    found = []
    for key, info in table.items():
        if key not in patterns:
            continue
        for m in patterns[key][1].finditer(text):
            start, end = m.start(), m.end()
            if key == "em_dash":  # take the spaces around a dash too, so a comma can go in its place
                start -= start > 0 and text[start - 1] == " "
                end += end < len(text) and text[end] == " "
            if end > start:
                found.append((start, -(end - start), key))
    out, end = [], -1
    for start, neg_len, key in sorted(found):
        if start < end:
            continue
        info = table[key]
        out.append({"start": start, "length": -neg_len, "phrase": key, "kind": hint_kind(key), "label": info["label"], "ratio": info["ratio"],
                    "own_hits": info["own_hits"], "ai_hits": info["ai_hits"]})
        end = start - neg_len
    return out


def sentence_span(text: str, start: int, end: int) -> tuple[int, int]:
    """The sentence holding text[start:end]: from after the last full stop, ! or ? (and its spaces) before it, to the
    first one at or after its end."""
    s = 0
    for m in re.finditer(r"[.!?][\"'”’)]*\s+", text[:start]):
        s = m.end()
    m = re.search(r"[.!?][\"'”’)]*", text[max(end, s):])
    e = max(end, s) + m.end() if m else len(text)
    return s, e
