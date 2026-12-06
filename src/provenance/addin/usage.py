"""Claude's token use, one line per request, kept on this PC so the cost can be estimated: never any text or key."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

USAGE_FILE = "claude_usage.jsonl"
FIELDS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
_lock = threading.Lock()


def record_usage(home: Path, model: str, usage: dict, purpose: str = "rewrite") -> None:
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "model": model, "purpose": purpose,
           **{k: int(usage.get(k) or 0) for k in FIELDS}}
    with _lock:
        Path(home).mkdir(parents=True, exist_ok=True)
        with open(Path(home) / USAGE_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")


def usage_totals(home: Path) -> dict:
    total = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "by_model": {}}
    path = Path(home) / USAGE_FILE
    if not path.exists():
        return total
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        m = total["by_model"].setdefault(row.get("model", "?"), {"requests": 0, "input_tokens": 0, "output_tokens": 0})
        for t in (total, m):
            t["requests"] += 1
            t["input_tokens"] += sum(row.get(k, 0) for k in FIELDS if k != "output_tokens")
            t["output_tokens"] += row.get("output_tokens", 0)
    return total
