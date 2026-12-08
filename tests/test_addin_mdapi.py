"""The check page's side of the service: opening a Markdown file, scanning it, writing changes and undoing them.

Every page here is made up.
"""

import urllib.request

import pytest

from provenance.addin.core import para_hash
from provenance.addin.ledger import ledger_path, record_undo
from provenance.remediate import disclosure_markdown, load_ledger
from test_addin_api import call, service  # noqa: F401  (service is a fixture)

ONE = ("The shop on the corner opens at nine each weekday and closes when the last loaf is sold, which in summer can be "
       "early in the afternoon. Orders placed the day before are held behind the counter with a name on the bag, and "
       "anyone passing may collect them for a neighbour who cannot get out, provided they say the name at the till.")
TWO = ("Our flour comes from a mill two valleys over, delivered on Tuesdays in paper sacks that are stacked by the back "
       "door until the morning shift carries them in. The rye is heavier than most people expect, so the dough rests "
       "overnight before it is shaped, and the crust darkens more than that of a white loaf baked beside it.")
THREE = ("Classes run on the first Saturday of the month for up to six people, who each take home what they make. Aprons "
         "are provided, closed shoes are asked for, and the kitchen is warm enough that a short sleeve is sensible. If "
         "a class is full, leave your telephone number and we will ring when a place comes free, usually within weeks.")
PAGE = f"---\r\ntitle: Baking\r\n---\r\n\r\n# The shop\r\n\r\n{ONE}\r\n\r\n{TWO}\r\n\r\n## Classes\r\n\r\n{THREE}\r\n"


@pytest.fixture
def page(tmp_path):
    path = tmp_path / "bakery.md"
    path.write_bytes(PAGE.encode("utf-8"))
    return path


def _open(service, page):
    base, api = service[0], service[1]
    status, out = call(base + "/md/open", {"token": api.sessions.token, "path": str(page)})
    assert status == 200, out
    return out["doc"]


def _read(service, doc):
    status, out = call(f"{service[0]}/md/read?doc={doc}")
    assert status == 200, out
    return out


def _write(service, doc, expect, text, group="g1"):
    view = _read(service, doc)
    return call(service[0] + "/md/write", {"doc": doc, "index": view["paragraphs"].index(expect), "expect": expect,
                                           "text": text, "group": group})


def _scan(service, doc):
    view = _read(service, doc)
    return call(service[0] + "/scan", {"docx_b64": "", "paragraphs": [], "sensitivity": "balanced", "doc_path": view["path"]})


# ---------------------------------------------------------------- open and read


def test_a_wrong_token_opens_nothing(service, page):
    base, api = service[0], service[1]
    status, out = call(base + "/md/open", {"token": "guess", "path": str(page)})
    assert status == 403 and api.sessions.by_path(str(page)) is None


def test_the_token_is_on_disk_for_the_launcher(service):
    api, home = service[1], service[4]
    assert (home / "launch.token").read_text(encoding="utf-8") == api.sessions.token and len(api.sessions.token) >= 20


@pytest.mark.parametrize("name", ["notes.docx", "notes.txt", "key"])
def test_only_markdown_and_yaml_open(service, tmp_path, name):
    (tmp_path / name).write_text("x", encoding="utf-8")
    base, api = service[0], service[1]
    status, out = call(base + "/md/open", {"token": api.sessions.token, "path": str(tmp_path / name)})
    assert status == 400 and ".md" in out["error"]


def test_open_then_read_gives_the_page_and_keeps_a_copy(service, page):
    doc = _open(service, page)
    view = _read(service, doc)
    assert view["doc"] == doc and view["name"] == "bakery.md" and view["can_undo"] is False
    assert ONE in view["paragraphs"]
    copies = list((service[4] / "backups").iterdir())
    assert len(copies) == 1 and copies[0].read_bytes() == page.read_bytes() and copies[0].suffix == ".md"


def test_the_same_file_opened_again_is_the_same_page(service, page):
    assert _open(service, page) == _open(service, page)
    assert len(list((service[4] / "backups").iterdir())) == 1


def test_reading_an_unknown_page_is_refused(service):
    status, out = call(f"{service[0]}/md/read?doc=nope")
    assert status == 404 and "paragraphs" not in out


# ---------------------------------------------------------------- scan


def test_scanning_a_page_places_every_passage(service, page):
    status, out = _scan(service, _open(service, page))
    assert status == 200 and out["passages"], out
    assert all(isinstance(x["word_index"], int) and x["word_index"] >= 0 for p in out["passages"] for x in p["paragraphs"])


def test_a_short_page_scores_no_words(service, tmp_path):
    short = tmp_path / "short.md"
    short.write_text("# Hours\n\n" + " ".join(["open"] * 60) + ".\n", encoding="utf-8")
    status, out = _scan(service, _open(service, short))
    assert status == 200 and out["words_scored"] == 0 and not out["passages"]


# ---------------------------------------------------------------- write and undo


def test_undo_puts_the_file_back_byte_for_byte(service, page):
    doc, before = _open(service, page), page.read_bytes()
    status, out = _write(service, doc, ONE, "We open at nine on weekdays.")
    assert status == 200 and out["can_undo"] and "We open at nine on weekdays." in out["paragraphs"]
    assert page.read_bytes() != before
    status, out = call(service[0] + "/md/undo", {"doc": doc})
    assert status == 200 and out["can_undo"] is False and page.read_bytes() == before


def test_writes_of_one_gesture_undo_together(service, page):
    doc, start = _open(service, page), page.read_bytes()
    _write(service, doc, ONE, "First change.", group="a")
    after_a = page.read_bytes()
    _write(service, doc, TWO, "Second change.", group="b")
    _write(service, doc, THREE, "Third change.", group="b")
    status, out = call(service[0] + "/md/undo", {"doc": doc})
    assert status == 200 and out["can_undo"] and page.read_bytes() == after_a
    status, out = call(service[0] + "/md/undo", {"doc": doc})
    assert status == 200 and not out["can_undo"] and page.read_bytes() == start


def test_undo_is_refused_after_an_edit_made_elsewhere(service, page):
    doc = _open(service, page)
    _write(service, doc, ONE, "We open at nine.")
    edited = page.read_bytes() + b"\r\nAdded in the editor.\r\n"
    page.write_bytes(edited)
    status, out = call(service[0] + "/md/undo", {"doc": doc})
    assert status == 409 and "changed" in out["error"] and page.read_bytes() == edited


def test_an_edit_made_elsewhere_is_never_written_over(service, page):
    doc = _open(service, page)
    index = _read(service, doc)["paragraphs"].index(ONE)
    edited = PAGE.replace("opens at nine", "opens at ten").encode("utf-8")
    page.write_bytes(edited)
    status, out = call(service[0] + "/md/write", {"doc": doc, "index": index, "expect": ONE, "text": "Mine.", "group": "g"})
    assert status == 409 and "Rescan" in out["error"] and page.read_bytes() == edited


def test_nothing_to_undo_is_said_plainly(service, page):
    status, out = call(service[0] + "/md/undo", {"doc": _open(service, page)})
    assert status == 409 and "nothing to undo" in out["error"].lower()


def test_an_undone_swap_leaves_the_review_log(service, page):
    base, api, eng, queue, home = service
    doc = _open(service, page)
    status, out = _scan(service, doc)
    stored = api.engine.scans[out["scan_id"]]
    p = out["passages"][0]
    old = next(x for x in stored["passages"][p["id"]]["paragraphs"])["text"]
    new = "We open at nine on weekdays."
    # a sentence swap and the write that follows it, as the panel does them
    path = ledger_path(stored["doc_path"], home)
    led = load_ledger(path)
    from provenance.addin.ledger import record_replace

    record_replace(led, stored["ledger_ids"][p["id"]], para_hash(old), para_hash(new), "fake-model", 0.99, 0.2, words=6)
    from provenance.remediate import save_ledger

    save_ledger(led, path)
    assert _write(service, doc, old, new)[0] == 200
    assert call(base + "/md/undo", {"doc": doc})[0] == 200
    led = load_ledger(path)
    item = next(f for f in led["flags"] if f["id"] == stored["ledger_ids"][p["id"]])
    assert item["status"] == "open" and [h["event"] for h in item["history"]][-1] == "replaced, then undone"


def test_record_undo_keeps_a_swap_that_still_stands():
    swap = lambda a, b: {"event": "replaced", "before_hash": a, "after_hash": b, "rewriter": "m", "words": 3}
    led = {"flags": [{"id": "P-001", "status": "replaced", "history": [swap("a", "b"), swap("c", "d")]}],
           "uncertain": [{"id": "U-001", "status": "replaced", "history": [swap("e", "f")]}], "edits": [swap("g", "h")]}
    for before, after in (("a", "b"), ("e", "f"), ("g", "h")):
        record_undo(led, before, after)
    assert led["flags"][0]["status"] == "replaced"  # the other paragraph of the passage is still swapped
    assert led["uncertain"][0]["status"] == "open"
    assert led["edits"][0]["event"] == "replaced, then undone"


def test_the_disclosure_does_not_count_an_undone_swap():
    led = {"manuscript": "x.md", "flags": [{"id": "P-001", "status": "replaced", "words": 40, "section": "", "probability": 0.99, "history": [
        {"event": "replaced", "before_hash": "a", "after_hash": "b", "rewriter": "undone-model", "words": 7}]}],
           "uncertain": [], "sensitivity": "balanced"}
    assert "undone-model" in disclosure_markdown(led, "x.md", "0" * 64)
    record_undo(led, "a", "b")
    assert "undone-model" not in disclosure_markdown(led, "x.md", "0" * 64)


# ---------------------------------------------------------------- the page itself


def test_check_page_is_the_panel_without_office(service):
    root = service[0][: -len("/api")]
    with urllib.request.urlopen(root + "/check.html") as r:
        check, ctype = r.read().decode("utf-8"), r.headers["Content-Type"]
    with urllib.request.urlopen(root + "/taskpane.html") as r:
        pane = r.read().decode("utf-8")
    assert ctype.startswith("text/html") and "appsforoffice" not in check
    assert 'href="check.css"' in check and check.index("md-word.mjs") < check.index('src="taskpane.js"')
    assert "appsforoffice" in pane and "md-word" not in pane


def test_another_file_asks_the_launcher(service):
    base, api = service[0], service[1]
    asked = []
    api.picker = lambda: asked.append(True)
    assert call(base + "/md/pick", {})[0] == 204 and asked == [True]
