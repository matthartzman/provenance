"""Read calibration/sources.yaml and gather every calibration text, by stratum.

Strata: A = your sent mail before 2022; B = your mail and documents from 2022 to 2024;
D = long documents you confirm; E = other people's pre-2022 writing; AI = AI-written text.
Strata A, B and D need your attestation that you are the sole author (``attested_sole_author:
true``). Near-duplicate windows (versions of one document, repeated mail) are kept once.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

import yaml

from .corpus import Sample, load_ai_corpus, load_other_corpus, load_own_docx
from .dedupe import NearDuplicateIndex
from .mail import load_mail

OWN_STRATA = ("A", "B", "D")
MIN_OWN_WORDS = 20_000
MIN_LONGFORM_WORDS = 5_000
MIN_AI_WINDOWS = 40


@dataclass
class Spec:
    id: str
    stratum: str
    kind: str
    path: str
    attested: bool = False
    date_from: Optional[str] = None
    date_limit: Optional[str] = None
    only: Optional[str] = None
    my_addresses: list[str] = field(default_factory=list)
    max_year: int = 2021
    role: str = "train"  # "test": scored and reported, never trained on or counted as known-human


@dataclass
class Collected:
    own: list[Sample] = field(default_factory=list)  # strata A, B, D
    other: list[Sample] = field(default_factory=list)  # stratum E
    ai: list[Sample] = field(default_factory=list)
    test: list[Sample] = field(default_factory=list)  # your own text of uncertain origin: scored, never trained on
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (source, reason)
    duplicates: int = 0


def load_specs(path: str | Path) -> list[Spec]:
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    specs = []
    for item in raw.get("sources", []):
        specs.append(
            Spec(
                id=str(item["id"]),
                stratum=str(item["stratum"]).upper(),
                kind=str(item["kind"]),
                path=str(item.get("path", "")),
                attested=bool(item.get("attested_sole_author", False)),
                date_from=item.get("date_from"),
                date_limit=item.get("date_limit"),
                only=item.get("only"),
                my_addresses=list(item.get("my_addresses", [])),
                max_year=int(item.get("max_year", 2021)),
                role=str(item.get("role", "train")).lower(),
            )
        )
    return specs


def _resolve(raw: str, sources_file: Path) -> Path:
    p = Path(raw)
    if p.is_absolute():
        return p
    for base in (Path.cwd(), sources_file.parent, sources_file.parent.parent):
        if (base / p).exists():
            return base / p
    return Path.cwd() / p


def collect(sources_file: str | Path, window_words: int = 150, progress=None) -> Collected:
    """``progress(text)`` is told what is being read, for a status line."""
    sources_file = Path(sources_file)
    out = Collected()
    dupes = NearDuplicateIndex()

    def keep_own(samples: list[Sample], role: str = "train") -> None:
        for s in samples:
            if dupes.seen(s.text):
                out.duplicates += 1
            else:
                (out.test if role == "test" else out.own).append(s)

    for spec in load_specs(sources_file):
        path = _resolve(spec.path, sources_file)
        if spec.stratum in OWN_STRATA and not spec.attested:
            out.skipped.append((spec.id, "not attested: set attested_sole_author: true if it is all yours"))
        elif spec.kind == "linkedin-export":
            out.skipped.append((spec.id, "LinkedIn is unused"))
        elif not path.exists():
            out.skipped.append((spec.id, f"not found: {path}"))
        elif spec.kind == "email-export":
            files = sorted(path.glob("*.mbox")) if path.is_dir() else [path]
            for f in files:
                tick = None
                if progress:
                    progress(f"Reading {f.name}...")
                    tick = lambda n, k, name=f.name: progress(f"Indexing {name} (first time only): {n:,} messages checked, {k:,} sent by you")
                m = load_mail(f, spec.stratum, spec.date_from, spec.date_limit, spec.my_addresses, window_words=window_words, progress=tick)
                keep_own(m.samples, spec.role)
                for reason, n in m.skipped.items():
                    out.skipped.append((f"{spec.id}: {n} messages", reason))
        elif spec.kind == "docx":
            files = sorted(p for p in path.rglob("*.docx") if not p.name.startswith("~$")) if path.is_dir() else [path]
            for f in files:
                try:
                    samples = load_own_docx(f, spec.only, window_words=window_words, stratum=spec.stratum)
                except Exception as exc:  # a damaged file is reported, not fatal
                    out.skipped.append((f.name, f"unreadable: {exc}"))
                    continue
                if not samples:
                    out.skipped.append((f.name, "fewer than 150 usable words" + (" in italics" if spec.only else "")))
                keep_own(samples, spec.role)
        elif spec.kind == "other-human-folder":
            c = load_other_corpus(path, max_year=spec.max_year, window_words=window_words)
            out.other += c.samples
            out.skipped += [(f"{spec.id}: {n}", r) for n, r in c.skipped]
        elif spec.kind == "ai-folder":
            c = load_ai_corpus(path, window_words=window_words)
            out.ai += c.samples
            out.skipped += [(f"{spec.id}: {n}", r) for n, r in c.skipped]
        else:
            out.skipped.append((spec.id, f"unknown kind {spec.kind!r}"))
    return out


def summarize(c: Collected) -> dict:
    """Windows, words and sources per stratum, and whether each requirement is met."""
    by: dict[str, dict] = defaultdict(lambda: {"windows": 0, "words": 0, "sources": set()})
    for s in c.own + c.other + c.ai + [replace(t, stratum=t.stratum + " (test only)") for t in c.test]:
        d = by[s.stratum]
        d["windows"] += 1
        d["words"] += s.words
        d["sources"].add(s.source_id)
    table = {k: {"windows": v["windows"], "words": v["words"], "sources": len(v["sources"])} for k, v in by.items()}
    own_words = sum(table.get(k, {}).get("words", 0) for k in OWN_STRATA)
    longform = table.get("D", {}).get("words", 0) + table.get("E", {}).get("words", 0)
    ai_windows = table.get("AI", {}).get("windows", 0)
    return {
        "strata": table,
        "own_words": own_words,
        "longform_words": longform,
        "ai_windows": ai_windows,
        "checks": {
            f"your own writing: {MIN_OWN_WORDS:,}+ words": own_words >= MIN_OWN_WORDS,
            f"long-form (your documents or other people's): {MIN_LONGFORM_WORDS:,}+ words": longform >= MIN_LONGFORM_WORDS,
            f"AI text: {MIN_AI_WINDOWS}+ windows": ai_windows >= MIN_AI_WINDOWS,
        },
        "duplicates_removed": c.duplicates,
    }
