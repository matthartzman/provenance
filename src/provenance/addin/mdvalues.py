"""The sentences in a settings block (or a whole .yaml file) that appear on the website, and changing one of them.

The rule is the author's: scan what will be posted. Search-engine fields, pricing notes and client quotes are not, and
values under eight words are labels, names, links and dates.
"""

from __future__ import annotations

import re

import yaml

from .mdblock import Block, Refused
from .mdinline import parse_inline

HIDDEN = {"description", "seo_title", "price_range", "price_from", "price_unit", "assessment_credit", "quote", "attribution"}
MIN_WORDS = 8
UNREADABLE = "The settings at the top of the file couldn't be read{where}. Check for a missing colon or an unclosed quote."
_KEY_LINE = re.compile(r"^(\s*(?:-\s+)?[A-Za-z_][\w-]*:\s+)(.*)$")


def _forgiven(text: str) -> tuple[str, dict[int, tuple[int, int]]]:
    """The settings as the site's builder reads them (an unquoted value holding ": " is quoted), and for each line it
    quoted, the columns the value has in the file."""
    out, quoted, block_indent = [], {}, None
    for n, line in enumerate(x.rstrip("\r") for x in text.split("\n")):
        indent = len(line) - len(line.lstrip())
        if block_indent is not None:
            if not line.strip() or indent > block_indent:
                out.append(line)
                continue
            block_indent = None
        m = _KEY_LINE.match(line)
        if m:
            value = m.group(2).rstrip()
            if value in ("|", ">", "|-", ">-"):
                block_indent = indent
            elif value and value[0] not in "\"'[{|>&*!" and (": " in value or value.endswith(":")):
                quoted[n] = (len(m.group(1)), len(m.group(1)) + len(value))
                line = m.group(1) + "'" + value.replace("'", "''") + "'"
        out.append(line)
    return "\n".join(out), quoted


def _load(text: str):
    return yaml.safe_load(_forgiven(text)[0])


def value_blocks(source: str, begin: int, end: int) -> list[Block]:
    """The posted sentences between ``begin`` and ``end``, in file order, each with the characters that hold it."""
    text = source[begin:end]
    readable, quoted = _forgiven(text)
    try:
        root = yaml.compose(readable, Loader=yaml.SafeLoader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = source[:begin].count("\n") + mark.line + 1 if mark else None
        raise Refused(UNREADABLE.format(where=f" (around line {line})" if line else "")) from exc
    starts = [begin] + [begin + m.end() for m in re.finditer("\n", text)]
    found: list[Block] = []

    def walk(node, key: str) -> None:
        if isinstance(node, yaml.MappingNode):
            for k, v in node.value:
                if str(k.value) not in HIDDEN:
                    walk(v, str(k.value))
        elif isinstance(node, yaml.SequenceNode):
            for v in node.value:
                walk(v, key)
        elif node.tag == "tag:yaml.org,2002:str" and len(node.value.split()) >= MIN_WORDS:
            a, b = node.start_mark, node.end_mark
            several = a.line != b.line
            if a.line in quoted:
                first, last = (starts[a.line] + c for c in quoted[a.line])
            else:
                first = starts[a.line] + a.column
                last = (starts[b.line] if b.line < len(starts) else end) + b.column
            inline = parse_inline(" ".join(node.value.split()))
            locked = "text over several lines" if several or node.style in ("|", ">") else inline.locked
            found.append(Block("value", inline.text, inline.spans, first, last, locked, True, key))

    if root is not None:
        walk(root, "")
    return found


def _leaves(node, path=()):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from _leaves(v, path + (k,))
    elif isinstance(node, list):
        for k, v in enumerate(node):
            yield from _leaves(v, path + (k,))
    else:
        yield path, node


def replace_value(source: str, begin: int, end: int, block: Block, rendered: str) -> str:
    """The file with one value changed, its quoting kept. The settings are read back as the builder reads them: only that
    value may differ."""
    old = source[block.start:block.end]
    double = '"' + rendered.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if old[:1] == '"':
        tries = [double]
    elif old[:1] == "'":
        tries = ["'" + rendered.replace("'", "''") + "'"]
    else:
        tries = [rendered, double]
    before = dict(_leaves(_load(source[begin:end])))
    for piece in tries:
        changed = source[:block.start] + piece + source[block.end:]
        try:
            after = dict(_leaves(_load(changed[begin:end + len(piece) - len(old)])))
        except yaml.YAMLError:
            continue
        differs = [k for k in before if after.get(k) != before[k]]
        if after.keys() == before.keys() and len(differs) == 1 and after[differs[0]] == rendered:
            return changed
    raise Refused("This value could not be changed without disturbing the settings around it: edit it in your editor.")
