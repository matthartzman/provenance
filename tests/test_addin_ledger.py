"""Each Replace from the add-in is recorded in the ledger and named in the disclosure."""

import copy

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
    assert "2 paragraph(s) contain text swapped in" in md.split("## Draft disclosure statement")[1].split("##")[0]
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


def test_a_rescan_retires_flags_it_no_longer_finds_and_keeps_replacements(scanned, tmp_path):
    report, flags, unsure = scanned
    base = flags[0]
    first = [dict(copy.deepcopy(base), id="P-001"), dict(copy.deepcopy(base), id="P-002", hash="elsewhere", block_indexes=[999]),
             dict(copy.deepcopy(base), id="P-003", hash="third", block_indexes=[998])]
    led, ids = open_ledger("C:/books/draft.docx", report, first, unsure, "balanced", home=tmp_path)
    record_replace(led, ids["P-003"], "a1", "b2", "gemma4:latest", 1.0, 0.95, words=40)
    save_ledger(led, ledger_path("C:/books/draft.docx", tmp_path))
    # the author replaced a paragraph in P-001 and scanned again: the same paragraphs, new text, a new passage
    led, ids = open_ledger("C:/books/draft.docx", report, [dict(base, id="P-001", hash="changed")], unsure, "balanced", home=tmp_path)
    status = {f["id"]: f["status"] for f in led["flags"]}
    assert status == {"P-001": "superseded", "P-002": "resolved", "P-003": "replaced", "P-004": "open"}
    assert [f["id"] for f in unresolved(led)] == ["P-004"]


def test_disclosure_counts_each_swapped_paragraph_once_with_its_words_and_new_score(scanned, tmp_path):
    report, flags, unsure = scanned
    base = flags[0]
    first = [dict(copy.deepcopy(base), id="P-001"), dict(copy.deepcopy(base), id="P-002", hash="again", block_indexes=list(base["block_indexes"]))]
    led, ids = open_ledger("C:/books/draft.docx", report, first, unsure, "balanced", home=tmp_path)
    record_replace(led, ids["P-001"], "a1", "b2", "gemma4:latest", 1.0, 1.0, words=40)
    record_replace(led, ids["P-002"], "b2", "c3", "gemma4:latest", 1.0, 0.95, words=35)  # the same paragraph, replaced again
    record_replace(led, ids["P-002"], "d4", "e5", "gemma4:latest", 0.95, 0.9, words=50)
    led["flags"].append(dict(base, id="P-009", status="superseded"))
    md = disclosure_markdown(led, "draft.docx", "0" * 64)
    statement = md.split("## Draft disclosure statement")[1].split("##")[0]
    assert "2 paragraph(s), about 85 words, contain text swapped in" in statement
    assert "P-009" not in md and "superseded" not in md
    assert "Passages flagged: 2 " in md
    assert f"{ids['P-002']} - " in md and "score 0.99, 0.90 after the replacements" in md


def test_a_replace_that_changed_nothing_does_not_hide_the_one_before_it(scanned, tmp_path):
    report, flags, unsure = scanned
    led, ids = open_ledger("C:/books/draft.docx", report, [copy.deepcopy(flags[0])], unsure, "balanced", home=tmp_path)
    record_replace(led, ids["P-001"], "a1", "b2", "gemma4:latest", 1.0, 1.0, words=40)
    record_replace(led, ids["P-001"], "b2", "b2", "gemma4:latest", 1.0, 1.0, words=40)
    statement = disclosure_markdown(led, "draft.docx", "0" * 64).split("## Draft disclosure statement")[1].split("##")[0]
    assert "1 paragraph(s), about 40 words, contain text swapped in" in statement


def test_kept_and_declared_passages_reach_the_disclosure(scanned, tmp_path):
    from provenance.addin.ledger import record_decision

    report, flags, unsure = scanned
    first = [dict(copy.deepcopy(flags[0]), id="P-001"), dict(copy.deepcopy(flags[0]), id="P-002", hash="two", block_indexes=[999])]
    led, ids = open_ledger("C:/books/draft.docx", report, first, unsure, "balanced", home=tmp_path)
    record_decision(led, ids["P-001"], "keep")
    record_decision(led, ids["P-002"], "disclose")
    assert unresolved(led) == []
    md = disclosure_markdown(led, "draft.docx", "0" * 64)
    assert "NOT READY" not in md and "Kept: the author states it is their own writing" in md
    assert "Portions of this manuscript were written with the assistance of an AI tool" in md


def test_keeping_a_passage_after_a_replace_still_discloses_the_swapped_paragraph(scanned, tmp_path):
    from provenance.addin.ledger import record_decision

    report, flags, unsure = scanned
    led, ids = open_ledger("C:/books/draft.docx", report, [copy.deepcopy(flags[0])], unsure, "balanced", home=tmp_path)
    record_replace(led, ids["P-001"], "a1", "b2", "gemma4:latest", 1.0, 0.95, words=40)
    record_decision(led, ids["P-001"], "keep")
    md = disclosure_markdown(led, "draft.docx", "0" * 64)
    assert "1 paragraph(s), about 40 words, contain text swapped in" in md
    assert "Replace swapped the rewrites counted above" in md and "changes no text of the manuscript" not in md
