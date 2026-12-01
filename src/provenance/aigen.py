"""Make AI-written calibration text from neutral topic prompts (no personal text is sent).

Each request asks a Claude model for a few hundred words of business prose on a generic
topic in one of several registers, so the detector sees AI text in genres like yours. The
output is saved to ``calibration/ai`` with a manifest row marking it ``unedited``. To teach
the tool about lightly edited AI text, edit some of these files yourself and set their
``edit_level`` to ``light`` in the manifest.
"""

from __future__ import annotations

import csv
import random
from pathlib import Path
from typing import Callable, Optional

TOPICS = [
    "why single points of failure in a supply chain are easy to miss until they fail",
    "how a mid-sized company should decide which services are truly critical to customers",
    "the difference between a risk register and a map of business impact",
    "what a board should ask management about cyber resilience",
    "how decision rights break down during a crisis and how to repair them",
    "why key-person dependence is a hidden operational risk",
    "how to run a tabletop exercise that changes behavior instead of filling a calendar",
    "the economics of downtime for a manufacturer with thin margins",
    "how vendor concentration creates risk that contracts alone cannot remove",
    "what leaders get wrong when they measure recovery time",
    "how to prioritize a portfolio of technology projects when capacity is limited",
    "why change programs stall after the first successful pilot",
    "how a new executive should spend the first ninety days listening",
    "the case for investing in resilience before an incident, with a short example",
    "how to explain a technical dependency to a non-technical board member",
    "what makes a post-incident review useful rather than defensive",
    "how a family-owned business should plan for a leadership transition",
    "the trade-off between efficiency and redundancy in operations",
    "how to build a simple governance rhythm for a small leadership team",
    "why culture shows up in how a company behaves under pressure",
    "how to choose between building and buying a capability",
    "what a useful executive summary does that a long report cannot",
    "how to talk to customers honestly after a service failure",
    "how a nonprofit board can oversee risk without micromanaging staff",
]
REGISTERS = [
    ("a chapter of a business book", 300),
    ("a board briefing memo", 250),
    ("a consultant's report section", 280),
    ("an email to a colleague", 170),
    ("an executive memo", 220),
    ("a blog post", 260),
]


def build_requests(n: int, seed: int = 0) -> list[dict]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        topic = TOPICS[i % len(TOPICS)] if n <= len(TOPICS) else rng.choice(TOPICS)
        register, words = rng.choice(REGISTERS)
        out.append(
            {
                "topic": topic,
                "register": register,
                "prompt": f"Write about {words} words for {register} on this topic: {topic}. "
                "Give only the finished text, with no title and no commentary.",
            }
        )
    return out


def estimate_output_tokens(requests: list[dict]) -> int:
    return int(sum(int(r["prompt"].split("about ")[1].split(" ")[0]) for r in requests) * 1.4)


def generate(
    folder: str | Path,
    n: int,
    complete: Callable[[str], str],
    model: str,
    seed: int = 0,
) -> list[Path]:
    """Write ``n`` generated files to ``folder`` using ``complete(prompt) -> text``; extend the manifest."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    manifest = folder / "manifest.csv"
    start = len(list(folder.glob("gen-*.txt")))
    new = not manifest.exists()
    written = []
    with open(manifest, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["file", "model", "edit_level", "register"])
        for i, req in enumerate(build_requests(n, seed)):
            text = complete(req["prompt"]).strip()
            path = folder / f"gen-{start + i + 1:03d}.txt"
            path.write_text(text + "\n", encoding="utf-8")
            w.writerow([path.name, model, "unedited", req["register"]])
            written.append(path)
    return written


def anthropic_completer(model: str, api_key: Optional[str] = None) -> Callable[[str], str]:
    """A ``complete`` function backed by the Anthropic API (needs ``uv sync --extra api``)."""
    import anthropic

    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()

    def complete(prompt: str) -> str:
        msg = client.messages.create(model=model, max_tokens=900, messages=[{"role": "user", "content": prompt}])
        return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")

    return complete
