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
    xent: Optional[np.ndarray] = None  # with a second (performer) model: cross-entropy of its predictions against the first's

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


def cross_entropy_rows(performer_logits: np.ndarray, observer_logits: np.ndarray) -> np.ndarray:
    """Per row: how surprised the observer is by what the performer expects, -sum p_perf * log q_obs."""
    def log_softmax(x):
        x = x.astype(np.float64)
        x = x - x.max(axis=1, keepdims=True)
        return x - np.log(np.exp(x).sum(axis=1, keepdims=True))

    lp, lq = log_softmax(performer_logits), log_softmax(observer_logits)
    return -(np.exp(lp) * lq).sum(axis=1)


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
    xent_mean = float(tokens.xent.mean()) if tokens.xent is not None and len(tokens.xent) == n else None
    return {
        # "Binoculars" score: the observer's surprisal divided by how surprised it is by the performer's expectations.
        # Machine text scores low; the ratio cancels most of the effect of topic and genre.
        "bino": float(tokens.nll.mean()) / xent_mean if xent_mean else None,
        "xent_mean": xent_mean,
        "nll_mean": float(tokens.nll.mean()),
        "nll_token_sd": float(tokens.nll.std(ddof=1)),
        "nll_sentence_sd": float(np.std(sentence_means, ddof=1)) if len(sentence_means) >= 3 else None,
        "n_tokens": int(n),
        "n_sentences_scored": len(sentence_means),
    }


class HFScorer:
    """A Hugging Face causal language model on the CPU (default: a 0.5-billion-parameter Qwen model)."""

    def __init__(self, model_name: str = "Qwen/Qwen2.5-0.5B", max_tokens: int = 1024, threads: Optional[int] = None):
        """``model_name`` may be ``observer+performer`` (for example ``Qwen/Qwen2.5-0.5B+Qwen/Qwen2.5-0.5B-Instruct``):
        the second model adds the cross-entropy ("Binoculars") signal. Both must share a tokenizer."""
        observer_name, _, performer_name = model_name.partition("+")
        self.performer = None
        try:
            import torch
            from transformers import AutoModelForCausalLM, AutoTokenizer
        except ImportError as exc:
            raise ScorerUnavailable("model libraries missing: run `uv sync --extra ml`") from exc
        try:
            self._torch = torch
            if threads:
                torch.set_num_threads(threads)
            self.tokenizer = AutoTokenizer.from_pretrained(observer_name)
            self.model = AutoModelForCausalLM.from_pretrained(observer_name).float().eval()
            if performer_name:
                perf_tok = AutoTokenizer.from_pretrained(performer_name)
                if perf_tok.get_vocab() != self.tokenizer.get_vocab():
                    raise ValueError("the two models use different tokenizers")
                self.performer = AutoModelForCausalLM.from_pretrained(performer_name).float().eval()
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
            perf_logits = self.performer(inputs).logits[0, :-1].float().numpy() if self.performer is not None else None
        xent = None
        if perf_logits is not None:
            xent = np.concatenate([cross_entropy_rows(perf_logits[i : i + 128], logits[i : i + 128]) for i in range(0, len(ids), 128)])
        return TokenNLL(token_nll(logits, np.array(ids)), np.array([o[0] for o in enc["offset_mapping"]]), xent)
