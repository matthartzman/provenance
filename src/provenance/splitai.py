"""Split one pasted chatbot reply into separate AI sample files and append manifest rows."""
from __future__ import annotations

import csv
import re
from pathlib import Path

MARK = re.compile(
    r"^\s*(?:[=\-_*~#]{3,}|(?:#+\s*)?\**(?:document|email|memo|post|chapter|section|file|sample|item)\s*#?\d{1,2}\**\s*[:.\-)]*\s*\**)\s*$",
    re.I | re.M,
)
MAX_WORDS = 900


def guess_register(text: str) -> str:
    head = text.strip()[:400].lower()
    if head.startswith("subject:") or re.match(r"(hi|hello|dear|hey)\b", head):
        return "an email to a colleague"
    if "board" in head[:200]:
        return "a board briefing memo"
    if head.startswith(("to:", "from:", "memo", "executive summary", "subject")) or "memorandum" in head[:100]:
        return "an executive memo"
    if re.match(r"(chapter|part)\s+\w+", head):
        return "a chapter of a business book"
    if re.match(r"\d+(\.\d+)*\s", head) or "assessment" in head[:150] or "findings" in head[:300]:
        return "a consultant's report section"
    return ""


def split_reply(text: str, min_words: int = 120) -> list[str]:
    cleaned = text.replace("\r\n", "\n")
    parts = [p.strip() for p in MARK.split(cleaned) if len(p.split()) >= min_words]
    if len(parts) == 1 and len(parts[0].split()) > MAX_WORDS:
        raise ValueError("Could not find separators between the documents (expected lines of ==== or ---).")
    return parts


def save_split(text: str, folder: Path, model: str, edit_level: str = "unedited") -> list[str]:
    parts = split_reply(text)
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / "manifest.csv"
    existing: set[str] = set()
    if manifest.is_file():
        with open(manifest, newline="", encoding="utf-8-sig") as f:
            existing = {(r.get("file") or "").strip() for r in csv.DictReader(f)}
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", model).strip("-") or "ai"
    new_file = not manifest.is_file()
    if not new_file:
        raw = manifest.read_bytes()
        if raw and not raw.endswith(b"\n"):
            with open(manifest, "ab") as mf:
                mf.write(b"\n")  # an earlier append may have left no line ending
    written: list[str] = []
    with open(manifest, "a", newline="", encoding="utf-8") as mf:
        w = csv.writer(mf)
        if new_file:
            w.writerow(["file", "model", "edit_level", "register"])
        n = 1
        for part in parts:
            while f"{safe}_{n:02d}.txt" in existing or (folder / f"{safe}_{n:02d}.txt").exists():
                n += 1
            name = f"{safe}_{n:02d}.txt"
            (folder / name).write_text(part + "\n", encoding="utf-8")
            w.writerow([name, model, edit_level, guess_register(part)])
            existing.add(name)
            written.append(name)
    return written
