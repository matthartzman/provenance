"""Make AI-written calibration text from neutral topic prompts (no personal text is sent).

Each request asks a Claude model for a few hundred words of business prose on a generic
topic in one of several registers, so the detector sees AI text in genres like yours. The
output is saved to ``calibration/ai`` with a manifest row marking it ``unedited``. To teach
the tool about lightly edited AI text, edit some of these files yourself and set their
``edit_level`` to ``light`` in the manifest.
"""

from __future__ import annotations

import csv
import json
import random
import re
import urllib.error
import urllib.request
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
    ("a chapter of a business book", 320),
    ("a board briefing memo", 280),
    ("a consultant's report section", 300),
    ("an email to a colleague", 220),
    ("an executive memo", 250),
    ("a blog post", 280),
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


MIN_WORDS = 150  # shorter outputs cannot fill a scoring window


def generate(
    folder: str | Path,
    n: int,
    complete: Callable[[str], str],
    model: str,
    seed: int = 0,
    retries: int = 2,
    progress: Optional[Callable[[int, int], None]] = None,
) -> list[Path]:
    """Write ``n`` generated files to ``folder`` using ``complete(prompt) -> text``; extend the manifest.

    An output under 150 words is requested again up to ``retries`` times, with a reminder of the length.
    """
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
            if progress:
                progress(i, n)
            try:
                text = complete(req["prompt"]).strip()
                for _ in range(retries):
                    if len(text.split()) >= MIN_WORDS:
                        break
                    text = complete(req["prompt"] + f" It must be at least {MIN_WORDS + 50} words long.").strip()
            except OllamaError as exc:
                raise OllamaError(f"{exc} Stopped after {len(written)} of {n} samples; those {len(written)} are saved. Run it again to add more.") from exc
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


class ClaudeKeyError(RuntimeError):
    """Anthropic refused the API key."""


def claude_http_completer(model: str, api_key: str, timeout: float = 300, on_usage=None, max_tokens: int = 900,
                          effort: Optional[str] = None) -> Callable[[str], str]:
    """A ``complete`` function that calls the Anthropic Messages API directly (no extra package to install).
    SENDS the prompt to Anthropic. ``on_usage(model, usage)`` gets each reply's token counts (never any text).
    Current Claude models think before answering and the thinking counts toward ``max_tokens``; ``effort`` ("low",
    "medium", "high") sets how much they think."""
    def complete(prompt: str) -> str:
        payload = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
        if effort:
            payload["output_config"] = {"effort": effort}
        body = json.dumps(payload).encode()
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=body, method="POST", headers={
            "x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = json.load(r)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise ClaudeKeyError(f"Anthropic refused the API key ({exc.code})") from exc
            raise RuntimeError(f"Anthropic answered {exc.code}: {exc.read()[:200].decode('utf-8', 'replace')}") from exc
        if on_usage:
            on_usage(model, out.get("usage") or {})
        text = "".join(b.get("text", "") for b in out.get("content", []) if b.get("type") == "text")
        if not text.strip() and out.get("stop_reason") == "max_tokens":
            raise RuntimeError(f"{model} ran out of room: its reasoning used the whole token limit before it wrote anything")
        return text

    return complete


_PREAMBLE = re.compile(r"^(?:sure|certainly|of course|okay|ok|here(?:'s| is| are))\b[^\n]{0,120}:\s*$", re.I)


def tidy(text: str) -> str:
    """Remove what local models often add around the answer: thinking blocks, a lead-in line, fences, quotes."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I).strip()
    text = re.sub(r"^```[a-z]*\n|\n```$", "", text).strip()
    lines = text.split("\n")
    if len(lines) > 1 and _PREAMBLE.match(lines[0].strip()):
        text = "\n".join(lines[1:]).strip()
    if len(text) > 1 and text[0] in "\"\u201c" and text[-1] in "\"\u201d":
        text = text[1:-1].strip()
    return text


class OllamaError(RuntimeError):
    """Ollama is not reachable or refused the request."""


def ollama_models(host: str = "http://localhost:11434", timeout: float = 10) -> list[str]:
    """Names of the models installed in a running Ollama."""
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=timeout) as r:
            return [m["name"] for m in json.load(r).get("models", [])]
    except (urllib.error.URLError, OSError) as exc:
        raise OllamaError(f"cannot reach Ollama at {host}: {exc}") from exc


def ollama_model_details(host: str = "http://localhost:11434", timeout: float = 10) -> list[dict]:
    """Each installed model's name, size on disk in bytes and parameter count as Ollama reports it ("7.6B")."""
    try:
        with urllib.request.urlopen(host.rstrip("/") + "/api/tags", timeout=timeout) as r:
            models = json.load(r).get("models", [])
    except (urllib.error.URLError, OSError) as exc:
        raise OllamaError(f"cannot reach Ollama at {host}: {exc}") from exc
    return [{"name": m["name"], "size": m.get("size") or 0, "parameter_size": (m.get("details") or {}).get("parameter_size", "")}
            for m in models]


def ollama_completer(model: str, host: str = "http://localhost:11434", temperature: float = 0.8, timeout: float = 900, min_words: int = 40):
    """A ``complete`` function backed by a local Ollama server (no key, nothing leaves your PC)."""
    url = host.rstrip("/") + "/api/chat"
    counter = {"n": 0}

    def complete(prompt: str) -> str:
        counter["n"] += 1
        body = json.dumps(
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "think": False,  # a thinking model (qwen4) otherwise reasons for minutes first; others ignore this
                "keep_alive": "30m",  # keep the model in memory between samples
                "options": {"temperature": temperature, "seed": counter["n"]},
            }
        ).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        data = None
        for attempt in (1, 2):  # a timeout is retried once: the first request also loads the model
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    data = json.load(r)
                break
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[:200]
                raise OllamaError(f"Ollama refused the request ({exc.code}): {detail}") from exc
            except (urllib.error.URLError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, TimeoutError) or isinstance(exc, TimeoutError) or "timed out" in str(exc):
                    if attempt == 2:
                        raise OllamaError(
                            f"{model} did not answer within {int(timeout)} seconds, twice. Ollama is reachable, but the model is too slow here "
                            "(or still loading, or another model is holding memory). Try --timeout 1800, or close other programs."
                        ) from exc
                    continue
                raise OllamaError(f"cannot reach Ollama at {host}: {exc}") from exc
        text = tidy((data.get("message") or {}).get("content", ""))
        if len(text.split()) < min_words:
            raise OllamaError(f"{model} returned almost no text; try another model")
        return text

    return complete
