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


def test_disclosure_counts_replaced_paragraphs_and_does_not_claim_the_text_is_untouched(scanned, tmp_path):
    report, flags, unsure = scanned
    led, ids = open_ledger("C:/books/draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    record_replace(led, ids["P-001"], "a1", "b2", "gemma4:latest", 0.91, 0.80)
    record_replace(led, ids["P-001"], "c3", "d4", "gemma4:latest", 0.80, 0.55)
    md = disclosure_markdown(led, "draft.docx", "0" * 64)
    assert "2 paragraph(s) in all" in md.split("## Draft disclosure statement")[1].split("##")[0]
    assert "changes no text of the manuscript" not in md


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


def test_ledgers_for_finds_the_add_in_ledger_by_path_or_by_name(scanned, tmp_path):
    from provenance.addin.ledger import ledgers_for

    report, flags, unsure = scanned
    doc = tmp_path / "books" / "draft.docx"
    open_ledger(str(doc), report, flags, unsure, "balanced", home=tmp_path)
    assert ledgers_for(doc, tmp_path) == [ledger_path(str(doc), tmp_path)]
    # a document Word opened from OneDrive records a web address: the file name still finds it
    open_ledger("https://d.docs.live.net/abc/Books/Other%20Draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    assert len(ledgers_for(tmp_path / "copy" / "Other Draft.docx", tmp_path)) == 1
    assert ledgers_for(tmp_path / "nothing.docx", tmp_path) == []


def test_cli_disclose_addin_writes_the_statement_from_the_add_in_ledger(scanned, tmp_path, book_docx, monkeypatch):
    import shutil

    from typer.testing import CliRunner

    import provenance.addin.install as install
    from provenance.cli import app

    report, flags, unsure = scanned
    doc = tmp_path / "draft.docx"
    shutil.copy(book_docx, doc)
    led, ids = open_ledger(str(doc), report, flags, unsure, "balanced", home=tmp_path / "home")
    record_replace(led, ids["P-001"], "a1", "b2", "gemma4:latest", 0.91, 0.55)
    save_ledger(led, ledger_path(str(doc), tmp_path / "home"))
    monkeypatch.setattr(install, "ADDIN_HOME", tmp_path / "home")
    res = CliRunner().invoke(app, ["disclose", str(doc), "--addin", "--out", str(tmp_path / "r")])
    assert res.exit_code == 0, res.output
    md = (tmp_path / "r" / "draft.disclosure.md").read_text(encoding="utf-8")
    assert "suggested rewrite" in md and "gemma4:latest" in md


def test_replacing_a_weak_passage_is_recorded_too(scanned, tmp_path):
    report, flags, unsure = scanned
    if not unsure:
        unsure = [{"id": "U-001", "window": 99, "section": "s", "anchors": [], "words": 150, "probability": 0.4, "reasons": []}]
    led, ids = open_ledger("C:/books/draft.docx", report, flags, unsure, "balanced", home=tmp_path)
    record_replace(led, ids[unsure[0]["id"]], "a", "b", "gemma4:latest", 0.4, 0.2)
    md = disclosure_markdown(led, "draft.docx", "0" * 64)
    assert "suggested rewrite" in md
