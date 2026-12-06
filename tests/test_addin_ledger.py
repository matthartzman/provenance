"""Each Replace from the add-in is recorded in the ledger and named in the disclosure."""

import pytest

from provenance.addin.ledger import ledger_path, open_ledger, record_replace
from provenance.docx_io import load
from provenance.remediate import save_ledger, build_flags, build_uncertain, disclosure_markdown, unresolved
from provenance.scan import run_scan
from test_remediate import FakeScorer, StubModel


@pytest.fixture
def scanned(book_docx):
    from provenance.signals.lexicon import load_lexicon

    report = run_scan(book_docx, scorer=FakeScorer(), model=StubModel(load_lexicon().version))
    parsed = load(book_docx)
    return report, build_flags(report, parsed, "balanced"), build_uncertain(report, parsed)


def test_record_replace_sets_status_and_history(scanned, tmp_path):
    report, flags, unsure = scanned
    led, ids = open_ledger("C:/books/draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    record_replace(led, ids["P-001"], "a1", "b2", "gemma4:latest", 0.91, 0.55)
    f = next(f for f in led["flags"] if f["id"] == ids["P-001"])
    assert f["status"] == "replaced"
    assert f["history"][-1] == {**f["history"][-1], "event": "replaced", "rewriter": "gemma4:latest",
                                "before_hash": "a1", "after_hash": "b2", "score_before": 0.91, "score_after": 0.55}
    assert led["manuscript"] == "draft.docx"


def test_disclosure_names_replaced_passages_and_rewriters(scanned, tmp_path):
    report, flags, unsure = scanned
    led, ids = open_ledger("C:/books/draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    for f in led["flags"]:
        f["status"] = "kept"
    record_replace(led, ids["P-001"], "a1", "b2", "gemma4:latest", 0.91, 0.55)
    md = disclosure_markdown(led, "draft.docx", "0" * 64)
    statement = md.split("## Draft disclosure statement")[1].split("##")[0]
    assert "suggested rewrite" in statement and "gemma4:latest" in statement
    assert "no passages were written with the assistance" not in statement  # would be untrue now
    assert ids["P-001"] not in [f["id"] for f in unresolved(led)]


def test_ledger_reopens_for_the_same_document_and_keeps_history(scanned, tmp_path):
    report, flags, unsure = scanned
    led, ids = open_ledger("C:/books/draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    record_replace(led, ids["P-001"], "a1", "b2", "gemma4:latest", 0.91, 0.55)
    save_ledger(led, ledger_path("C:/books/draft.docx", tmp_path))  # the service saves after every Replace
    again, ids2 = open_ledger("C:/books/draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    assert ids2["P-001"] == ids["P-001"] and len(again["flags"]) == len(flags)
    assert next(f for f in again["flags"] if f["id"] == ids["P-001"])["status"] == "replaced"
    assert ledger_path("C:/books/draft.docx", tmp_path) != ledger_path("C:/books/other.docx", tmp_path)


def test_a_new_flag_on_rescan_gets_a_fresh_id(scanned, tmp_path):
    report, flags, unsure = scanned
    led, ids = open_ledger("C:/books/draft.docx", report, flags[:1], unsure, "balanced", home=tmp_path)
    again, ids2 = open_ledger("C:/books/draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    assert len(again["flags"]) == len(flags) and len(set(ids2.values())) == len(flags)


def test_replacing_a_weak_passage_is_recorded_too(scanned, tmp_path):
    report, flags, unsure = scanned
    if not unsure:
        unsure = [{"id": "U-001", "window": 99, "section": "s", "anchors": [], "words": 150, "probability": 0.4, "reasons": []}]
    led, ids = open_ledger("C:/books/draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    record_replace(led, ids[unsure[0]["id"]], "a", "b", "gemma4:latest", 0.4, 0.2)
    md = disclosure_markdown(led, "draft.docx", "0" * 64)
    assert "suggested rewrite" in md
