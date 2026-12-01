"""Surprisal signal: how predictable a window is to a small open language model.

Text written by a language model tends to be unusually predictable (low mean negative
log-probability per token) and unusually even from sentence to sentence (low variation
of sentence-level surprisal, often called burstiness). Human writing is more uneven.

The maths (:func:`token_nll`, :func:`surprisal_features`) works on plain numpy arrays, so it
is tested without a model. :class:`HFScorer` runs a Hugging Face causal model on the CPU
and needs the ``ml`` extra (``uv sync --extra ml``) and a one-off model download.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol, Sequence

import numpy as np


class ScorerUnavailable(RuntimeError):
    """The model libraries are not installed or the model could not be loaded."""


@dataclass
class TokenNLL:
    nll: np.ndarray  # negative log-probability (nats) of each token given the tokens before it
    starts: np.ndarray  # character offset where each token starts in the scored text

    @classmethod
    def empty(cls) -> "TokenNLL":
        return cls(np.zeros(0), np.zeros(0, dtype=int))


class Scorer(Protocol):
    def score(self, text: str) -> TokenNLL: ...


def token_nll(logits: np.ndarray, targets: np.ndarray) -> np.ndarray:
    """Negative log-probability of ``targets[i]`` under row ``i`` of ``logits`` (stable log-softmax)."""
    logits = logits.astype(np.float64)
    peak = logits.max(axis=1, keepdims=True)
    lse = peak[:, 0] + np.log(np.exp(logits - peak).sum(axis=1))
    return lse - logits[np.arange(len(targets)), targets]


def surprisal_features(tokens: TokenNLL, spans: Sequence[tuple[int, int]], min_tokens: int = 5) -> Optional[dict]:
    """Window-level surprisal numbers, or None if the window has too few tokens."""
    n = len(tokens.nll)
    if n < min_tokens:
        return None
    sentence_means = []
    for start, end in spans:
        mask = (tokens.starts >= start) & (tokens.starts < end)
        if mask.sum() >= min_tokens:
            sentence_means.append(float(tokens.nll[mask].mean()))
    return {
        "nll_mean": float(tokens.nll.mean()),
        "nll_token_sd": float(tokens.nll.std(ddof=1)),
        "nll_sentence_sd": float(np.std(sentence_means, ddof=1)) if len(sentence_means) >= 3 else None,
        "n_tokens": int(n),
        "n_sentences_scored": len(sentence_means),
    }


class HFScorer:
    """A Hugging Face causal language model on the CPU (default: a 0.5-billion-parameter Qwen model)."""

    def __init__(self, model_name: str = "Qwen/Qwen2.5-0.5B", max_tokens: int = 1024, threads: Optional[int] = None):
        try:
            import torch
            from transformers import AutoModelForCausalLM, AutoTokenizer
        except ImportError as exc:
            raise ScorerUnavailable("model libraries missing: run `uv sync --extra ml`") from exc
        try:
            self._torch = torch
            if threads:
                torch.set_num_threads(threads)
            self.tokenizer = AutoTokenizer.from_pretrained(model_name)
            self.model = AutoModelForCausalLM.from_pretrained(model_name).float().eval()
        except Exception as exc:  # network, disk or model-name problems
            raise ScorerUnavailable(f"could not load model {model_name!r}: {exc}") from exc
        self.max_tokens = max_tokens
        tok = self.tokenizer
        self._lead = tok.bos_token_id if tok.bos_token_id is not None else tok.eos_token_id

    def score(self, text: str) -> TokenNLL:
        enc = self.tokenizer(
            text, add_special_tokens=False, return_offsets_mapping=True, truncation=True, max_length=self.max_tokens - 1
        )
        ids = enc["input_ids"]
        if len(ids) < 2:
            return TokenNLL.empty()
        torch = self._torch
        inputs = torch.tensor([[self._lead] + ids])
        with torch.inference_mode():
            logits = self.model(inputs).logits[0, :-1].float().numpy()
        return TokenNLL(token_nll(logits, np.array(ids)), np.array([o[0] for o in enc["offset_mapping"]]))
