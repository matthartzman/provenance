"""A block of a file on the check page, and the error for a change that is not made."""

from __future__ import annotations

from dataclasses import dataclass

from .mdinline import Span


class Refused(ValueError):
    """A change that is not made, with the reason in the author's words."""


@dataclass
class Block:
    kind: str  # heading, paragraph, item, quote, value, or other (shown, never listed)
    text: str  # what a reader sees
    spans: tuple[Span, ...] = ()
    start: int = 0  # the characters of the file holding the words
    end: int = 0
    locked: str = ""  # why it is never changed automatically
    checked: bool = False  # whether the scan scores it
    field: str = ""  # a settings value's name
    level: int = 0  # a heading's
