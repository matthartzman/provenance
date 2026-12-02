"""Gmail export (MBOX) importer: your sent mail as calibration text (strata A and B).

Runs on your PC. Reads the Sent folder of a Google Takeout export, keeps only what you
wrote, and yields windows of text. Nothing is stored except the numbers computed later.

What is removed from each message: quoted replies and forwards, signatures and closing
lines, disclaimers, URLs and e-mail addresses. What is skipped altogether, and counted by
reason: messages not sent by you, automatic replies, mail dated outside the range, fewer
than 100 words of your own text, text that is not English, near-duplicates, and mail beyond
a 10% share per recipient (so one relationship's tone does not dominate).
"""

from __future__ import annotations

import html
import mailbox
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from email.message import Message
from email.parser import BytesHeaderParser
from email.utils import getaddresses, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Optional

from .corpus import Sample
from .dedupe import NearDuplicateIndex
from .segment import normalise, pool_into_windows

MIN_WORDS = 100
RECIPIENT_CAP = 0.10
_STOPWORDS = set(
    "the of and to a in that is was for it with as on be at by this not are but from or have an they you we i "
    "will would can our your their has had were been if so what when which there about".split()
)

_CUTS = [
    re.compile(r"^[ \t]*On\s[^\n]{0,300}?(?:\n[^\n]{0,200})?\bwrote:[ \t]*$", re.M | re.I),
    re.compile(r"^[ \t]*-{2,}\s*(?:Original Message|Forwarded message)\s*-{2,}", re.M | re.I),
    re.compile(r"^[ \t]*Begin forwarded message:", re.M | re.I),
    re.compile(r"^[ \t]*From:[^\n]+\n[ \t]*(?:Sent|Date):", re.M),
    re.compile(r"^[ \t]*_{10,}[ \t]*$", re.M),
    re.compile(r"^[ \t]*Sent from my (?:iPhone|iPad|Android|BlackBerry|Samsung)[^\n]*$", re.M | re.I),
    re.compile(r"^-- ?$", re.M),
    re.compile(
        r"^[ \t]*(?:confidentiality notice|disclaimer|this (?:e-?mail|message)[^\n]{0,100}(?:confidential|intended))",
        re.M | re.I,
    ),
]
_CLOSING = re.compile(
    r"^(?:best|best regards|regards|kind regards|warm regards|warmly|thanks|thank you|thx|sincerely|cheers|"
    r"take care|talk soon|many thanks|respectfully)[,.! ]*$",
    re.I,
)
_URL = re.compile(r"(?:https?://|www\.)\S+", re.I)
_ADDRESS = re.compile(r"\S+@\S+\.\S+")
_AUTO_SUBJECT = re.compile(r"^(?:undeliverable|automatic reply|auto(?:matic)?[- ]?reply|out of office|delivery status)", re.I)


class _Html(HTMLParser):
    """HTML to text, dropping quoted blocks, scripts and styles."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("blockquote", "script", "style") or "gmail_quote" in (a.get("class") or ""):
            self._skip += 1
        elif tag in ("br", "p", "div", "li", "tr"):
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("blockquote", "script", "style") and self._skip:
            self._skip -= 1
        elif tag in ("p", "div", "li", "tr"):
            self.out.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.out.append(data)


def _decode(part: Message) -> str:
    payload = part.get_payload(decode=True) or b""
    return payload.decode(part.get_content_charset() or "utf-8", "replace")


def body_text(msg: Message) -> str:
    """Plain text of a message: the text/plain part, else the HTML part converted."""
    plain, rich = [], []
    for part in msg.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        kind = part.get_content_type()
        if kind == "text/plain":
            plain.append(_decode(part))
        elif kind == "text/html":
            rich.append(_decode(part))
    if plain:
        return "\n".join(plain)
    if rich:
        parser = _Html()
        parser.feed("\n".join(rich))
        return html.unescape("".join(parser.out))
    return ""


def clean_body(text: str) -> str:
    """Only the new text the sender wrote: no quotes, forwards, signature, disclaimer, URLs or addresses."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    cut = min([m.start() for rx in _CUTS if (m := rx.search(text))] or [len(text)])
    lines = [ln for ln in text[:cut].split("\n") if not ln.lstrip().startswith(">")]
    nonempty = [i for i, ln in enumerate(lines) if ln.strip()]
    for i in reversed(nonempty[-10:]):
        if _CLOSING.match(lines[i].strip()):
            lines = lines[:i]
            break
    text = _ADDRESS.sub("", _URL.sub("", "\n".join(lines)))
    return normalise(re.sub(r"\n{3,}", "\n\n", text))


def looks_english(text: str) -> bool:
    tokens = re.findall(r"[a-z']+", text.lower())
    return bool(tokens) and sum(t in _STOPWORDS for t in tokens) / len(tokens) >= 0.25


@dataclass
class MailCorpus:
    samples: list[Sample] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    messages_kept: int = 0
    words: int = 0


@dataclass
class _Candidate:
    when: date
    recipient: str
    text: str
    words: int


def _sent_by_you(msg: Message, my_addresses: Iterable[str]) -> Optional[bool]:
    labels = msg.get("X-Gmail-Labels")
    if labels is not None:
        return "sent" in [x.strip().lower() for x in labels.split(",")]
    mine = {a.lower() for a in my_addresses}
    if not mine:
        return None
    return any(addr.lower() in mine for _, addr in getaddresses(msg.get_all("From", [])))


@dataclass
class _Scanned:
    when: date
    recipient: str
    text: str
    words: int
    status: str  # "ok", "short" or "english"


_SCAN_CACHE: dict = {}


def _scan_mbox(path: Path, my_addresses: tuple) -> tuple[list[_Scanned], Counter]:
    """Read every message once. The result is cached so strata A and B do not each re-read a 1 GB export."""
    st = path.stat()
    key = (str(path.resolve()), st.st_size, st.st_mtime_ns, tuple(sorted(a.lower() for a in my_addresses)))
    if key in _SCAN_CACHE:
        return _SCAN_CACHE[key]
    skipped: Counter = Counter()
    found: list[_Scanned] = []
    box = mailbox.mbox(str(path))
    headers = BytesHeaderParser()
    for k in box.iterkeys():
        # read only the headers first: most of an all-mail export was not sent by you, and is skipped cheaply
        with box.get_file(k) as fh:
            sent = _sent_by_you(headers.parse(fh), my_addresses)
        if sent is None:
            skipped["cannot tell it was sent by you (no Gmail label; give your address)"] += 1
            continue
        if not sent:
            skipped["not sent by you"] += 1
            continue
        msg = box.get_message(k)
        subject = str(msg.get("Subject") or "")
        auto = (msg.get("Auto-Submitted") or "no").lower() != "no" or msg.get("X-Autoreply") or msg.get("X-Autorespond")
        if auto or _AUTO_SUBJECT.match(subject.strip()):
            skipped["automatic reply or bounce"] += 1
            continue
        try:
            when = parsedate_to_datetime(str(msg.get("Date"))).date()
        except (TypeError, ValueError):
            skipped["no readable date"] += 1
            continue
        text = clean_body(body_text(msg))
        words = len(text.split())
        if words < MIN_WORDS:
            found.append(_Scanned(when, "", "", words, "short"))
        elif not looks_english(text):
            found.append(_Scanned(when, "", "", words, "english"))
        else:
            to = getaddresses(msg.get_all("To", []))
            found.append(_Scanned(when, (to[0][1].lower() if to else "(none)"), text, words, "ok"))
    _SCAN_CACHE.clear()  # keep one export in memory at a time
    _SCAN_CACHE[key] = (found, skipped)
    return found, skipped


def load_mail(
    path: str | Path,
    stratum: str = "A",
    date_from: Optional[str] = None,
    date_limit: Optional[str] = None,
    my_addresses: Iterable[str] = (),
    window_words: int = 150,
) -> MailCorpus:
    """Read an MBOX of sent mail and return windows of your own text for ``stratum``."""
    start = date.fromisoformat(date_from) if date_from else date.min
    end = date.fromisoformat(date_limit) if date_limit else date.max
    out = MailCorpus()
    cands: list[_Candidate] = []
    dupes = NearDuplicateIndex()

    found, scan_skipped = _scan_mbox(Path(path), tuple(my_addresses))
    for reason, n in scan_skipped.items():
        out.skipped[reason] += n
    for r in found:
        if not (start <= r.when < end):
            out.skipped["outside the date range"] += 1
        elif r.status == "short":
            out.skipped[f"under {MIN_WORDS} words of your own text"] += 1
        elif r.status == "english":
            out.skipped["not English"] += 1
        elif dupes.seen(r.text):
            out.skipped["near-duplicate"] += 1
        else:
            cands.append(_Candidate(r.when, r.recipient, r.text, r.words))

    # no recipient may supply more than 10% of the words (only meaningful with enough recipients)
    total = sum(c.words for c in cands)
    if len({c.recipient for c in cands}) >= 10:
        used: Counter = Counter()
        kept = []
        for c in sorted(cands, key=lambda c: c.when):
            if used[c.recipient] + c.words > RECIPIENT_CAP * total:
                out.skipped["over the 10% share per recipient"] += 1
            else:
                used[c.recipient] += c.words
                kept.append(c)
        cands = kept

    cands.sort(key=lambda c: c.when)
    out.messages_kept = len(cands)
    groups, insufficient = pool_into_windows(cands, lambda c: c.words, window_words)
    if not insufficient:
        for g in groups:
            text = "\n\n".join(c.text for c in g)
            year = g[0].when.year
            out.samples.append(Sample(stratum, f"mail:{year}", year, text, len(text.split())))
    out.words = sum(s.words for s in out.samples)
    return out


def extract_sent(
    src: str | Path,
    dst: str | Path,
    my_addresses: Iterable[str] = (),
    progress=None,
) -> tuple[int, int]:
    """Copy only the messages you sent from a large export into a new MBOX. Returns (copied, scanned).

    After this you can delete the big file: the copy holds your own mail only.
    """
    dst = Path(dst)
    if dst.exists():
        raise FileExistsError(f"{dst} already exists")
    dst.parent.mkdir(parents=True, exist_ok=True)
    box = mailbox.mbox(str(src))
    out = mailbox.mbox(str(dst), create=True)
    headers = BytesHeaderParser()
    copied = scanned = 0
    try:
        for key in box.iterkeys():
            scanned += 1
            with box.get_file(key) as fh:
                sent = _sent_by_you(headers.parse(fh), my_addresses)
            if sent:
                out.add(box.get_bytes(key))
                copied += 1
                if copied % 500 == 0:
                    out.flush()
            if progress and scanned % 1000 == 0:
                progress(scanned, copied)
        out.flush()
    finally:
        out.close()
    return copied, scanned
