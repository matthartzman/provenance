"""Safe recalibration: build a candidate, compare it with the installed calibration on the same checks, and install it
only when it is better and loses nothing. Never loosens a check: the checks themselves are the calibration's own.

Rules, in order:
1. The candidate must pass every check the installed calibration passes.
2. No source of AI text may be caught less often at the balanced setting by more than ``MAX_SOURCE_DROP``: a total that
   rises only because easy samples were added is not progress.
3. Then it is installed if it passes more checks, or the same checks while catching more unedited AI text at the
   balanced setting (by at least ``MIN_GAIN``) without wrongly flagging more of the author's writing at the strict one.

Where the candidate carries ``metrics["paired"]`` (``calibrate`` with the installed calibration as its baseline), the
rules compare the two on the same held-out windows: the installed one's own figures were measured on the samples it was
built from, which leave out every sample added since, often the hardest.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
import shutil
import time
from pathlib import Path
from typing import Optional

MAX_SOURCE_DROP = 0.05
MIN_GAIN = 0.005
LOG_FIELDS = ["at", "installed", "checks_passed", "recall_unedited_balanced", "recall_strict", "own_false_flags_strict",
              "ece", "splice_f1", "ai_windows", "weakest_sources", "why"]


def summary(cal: dict) -> dict:
    m = cal["metrics"]
    gates = cal.get("gates") or {}
    return {
        "gates": gates,
        "passed": sum(v is True for v in gates.values()),
        "total": sum(v is not None for v in gates.values()),
        "recall": m["recall_balanced"]["unedited"]["rate"],
        "recall_strict": m["modes"]["strict"]["recall"],
        "own_strict": m["modes"]["strict"]["own_false_flag_rate"],
        "ece": m.get("ece"),
        "splice_f1": (m.get("splice_f1") or {}).get("smoothed"),
        "ai_windows": (cal.get("counts") or {}).get("AI"),
        "by_source": m["modes"]["balanced"].get("by_generator") or {},
    }


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def decide(old: dict, new: dict) -> tuple[bool, list[str]]:
    """(install?, reasons in plain words)."""
    lost = [g for g, v in old["gates"].items() if v is True and new["gates"].get(g) is not True]
    if lost:
        return False, [f"would fail a check the installed one passes: {'; '.join(lost)}"]
    drops = [f"{s} {_pct(old['by_source'][s])} to {_pct(r)}" for s, r in new["by_source"].items()
             if s in old["by_source"] and r < old["by_source"][s] - MAX_SOURCE_DROP]
    if drops:
        return False, ["catches less of some AI text at the balanced setting: " + "; ".join(drops)]
    if new["passed"] > old["passed"]:
        return True, [f"passes {new['passed']} of {new['total']} checks (was {old['passed']})"]
    if new["recall"] >= old["recall"] + MIN_GAIN and new["own_strict"] <= old["own_strict"]:
        return True, [f"catches {_pct(new['recall'])} of unedited AI text at balanced (was {_pct(old['recall'])}), "
                      f"no more of your writing flagged"]
    return False, [f"not better: unedited AI text caught {_pct(new['recall'])} (installed {_pct(old['recall'])}), "
                   f"your writing flagged at strict {100 * new['own_strict']:.1f}% (installed {100 * old['own_strict']:.1f}%)"]


def install_if_better(installed: Path, candidate: Path, stamp: Optional[str] = None) -> tuple[bool, list[str], Optional[Path]]:
    """Compare; when better, keep the installed one as a dated backup and put the candidate in its place."""
    new = json.loads(Path(candidate).read_text(encoding="utf-8"))
    if not Path(installed).exists():
        shutil.move(str(candidate), str(installed))
        return True, ["no calibration was installed"], None
    paired = (new.get("metrics") or {}).get("paired")
    if paired:
        ok, why = decide(paired["installed"], paired["candidate"])
        why = why + ["(both trained on the same folds and measured on the same windows: today's samples)"]
    else:
        ok, why = decide(summary(json.loads(Path(installed).read_text(encoding="utf-8"))), summary(new))
    if not ok:
        return False, why, None
    backup = Path(installed).with_name(f"{Path(installed).stem}_{stamp or time.strftime('%Y-%m-%d_%H%M')}.json")
    shutil.copy2(installed, backup)
    shutil.move(str(candidate), str(installed))
    return True, why, backup


def installed_files(cal: dict, ai_folders: list) -> Optional[set]:
    """The AI sample files a calibration was built from: as it recorded them, or, for one made before it recorded
    them, every file listed in the AI folders' manifests that was last written before the calibration was made."""
    if cal.get("ai_files"):
        return set(cal["ai_files"])
    if not cal.get("created"):
        return None
    made = datetime.fromisoformat(cal["created"]).timestamp()
    found = set()
    for folder in ai_folders:
        manifest = Path(folder) / "manifest.csv"
        if not manifest.is_file():
            continue
        with open(manifest, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                name = (row.get("file") or "").strip()
                if name and (Path(folder) / name).is_file() and (Path(folder) / name).stat().st_mtime <= made:
                    found.add(name)
    return found


def log_row(s: dict, installed: bool, why: list[str]) -> dict:
    weakest = sorted(s["by_source"].items(), key=lambda kv: kv[1])[:3]
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M"), "installed": "yes" if installed else "no",
        "checks_passed": f"{s['passed']}/{s['total']}", "recall_unedited_balanced": round(s["recall"], 3),
        "recall_strict": round(s["recall_strict"], 3), "own_false_flags_strict": round(s["own_strict"], 4),
        "ece": None if s["ece"] is None else round(s["ece"], 3), "splice_f1": None if s["splice_f1"] is None else round(s["splice_f1"], 3),
        "ai_windows": s["ai_windows"], "weakest_sources": "; ".join(f"{k} {_pct(v)}" for k, v in weakest), "why": " ".join(why),
    }


def append_log(path: Path, row: dict) -> None:
    """Numbers only, one row per run: the record of the effort to pass every check."""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)
