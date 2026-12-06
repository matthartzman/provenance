"""The add-in service's API: scan, suggestions, prioritise, replace and settings, over a real local server."""

import base64
import json
import threading
import urllib.error
import urllib.request

import pytest

from provenance.addin.api import Api
from provenance.addin.core import Engine, para_hash
from provenance.addin.ledger import ledger_path
from provenance.addin.rewrite import RewriteQueue
from provenance.addin.server import make_server
from provenance.docx_io import load
from provenance.remediate import load_ledger
from provenance.signals.lexicon import load_lexicon
from test_addin_core import Cal, TABLE
from test_remediate import FakeScorer


def factory(temperature):
    return lambda prompt: "Short rewrite."


@pytest.fixture
def service(tmp_path):
    eng = Engine(Cal(TABLE), FakeScorer(), load_lexicon(), home=tmp_path)
    queue = RewriteQueue(eng, factory, [], tmp_path / "cache", "fake-model")
    api = Api(eng, queue, home=tmp_path, samples=[])
    srv = make_server(port=0, tls=False, api=api)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/api", api, eng, queue, tmp_path
    srv.shutdown()
    srv.server_close()


def call(url, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _scan(base, book_docx, doc_path="C:/books/draft.docx"):
    word = [b.text for b in load(book_docx).blocks if b.part == "body"]
    body = {"docx_b64": base64.b64encode(book_docx.read_bytes()).decode(), "paragraphs": word, "sensitivity": "balanced", "doc_path": doc_path}
    return call(base + "/scan", body)


def test_scan_then_suggestions_round_trip(service, book_docx):
    base, api, eng, queue, _ = service
    status, out = _scan(base, book_docx)
    assert status == 200 and out["passages"] and out["suggestions"]["total"] >= 1
    p = out["passages"][0]
    h = p["paragraphs"][0]["hash"]
    status, s = call(f"{base}/suggestions?scan_id={out['scan_id']}&hash={h}")
    assert status == 200 and s["state"] == "pending" and s["tip"] == p["tip"]
    queue.run_pending()
    status, s = call(f"{base}/suggestions?scan_id={out['scan_id']}&hash={h}")
    assert s["state"] == "ready"  # Cal scores everything 0.99, so no rewrite qualifies
    assert s["rewrites"] == [] and "No rewrite scored lower" in s["reason"]


def test_unknown_scan_id_is_gone(service):
    base = service[0]
    status, out = call(f"{base}/suggestions?scan_id=nope&hash=x")
    assert status == 410 and "Rescan" in out["error"]
    status, out = call(base + "/replace", {"scan_id": "nope", "passage_id": "P-001", "hash": "x", "current_text": "", "rewrite_index": 0})
    assert status == 410


def _with_a_qualifying_rewrite(service, book_docx):
    base, api, eng, queue, home = service
    eng.passage_both = lambda texts: (0.10, -3.0) if "Short rewrite." in texts else (0.99, 5.0)
    status, out = _scan(base, book_docx)
    p = out["passages"][0]
    para = p["paragraphs"][0]
    queue.run_pending()
    return base, out, p, para, home


def test_replace_refuses_stale_paragraph(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    before = ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8")
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": para["hash"],
                                           "current_text": para["text"] + " I edited this.", "rewrite_index": 0})
    assert status == 409 and "changed since the scan" in res["error"]
    assert ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8") == before


def test_replace_records_ledger_and_returns_new_group(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": para["hash"],
                                           "current_text": para["text"], "rewrite_index": 0})
    assert status == 200 and res["text"] == "Short rewrite." and res["score"] == 0.1 and res["group"] is None
    assert res["new_hash"] == para_hash("Short rewrite.")
    led = load_ledger(ledger_path("C:/books/draft.docx", home))
    replaced = [f for f in led["flags"] if f["status"] == "replaced"]
    assert len(replaced) == 1 and replaced[0]["history"][-1]["rewriter"] == "fake-model"
    assert replaced[0]["history"][-1]["score_after"] == 0.1


def test_replace_reports_progress_on_the_raw_score_when_the_shown_score_cannot_move(service, book_docx):
    # Near the top the calibration is flat: one paragraph rewritten leaves the passage at 0.99, so say how far it moved
    base, api, eng, queue, home = service
    eng.passage_both = lambda texts: (0.99, 5.0 - sum(t == "Short rewrite." for t in texts))
    eng.logit_at = lambda p: 1.0
    status, out = _scan(base, book_docx)
    p = next(x for x in out["passages"] if len(x["paragraphs"]) >= 2)
    queue.run_pending()
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": first["hash"],
                                           "current_text": first["text"], "rewrite_index": 0})
    assert status == 200 and res["score"] == 0.99 and res["group"] == "strong"
    assert res["progress"] == 0.25  # raw 5 -> 4, with the cut-off at 1
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": second["hash"],
                                           "current_text": second["text"], "rewrite_index": 0})
    assert res["progress"] == 0.5  # measured from where the passage started, not from the last replace
    stored = api.engine.scans[out["scan_id"]]["passages"][p["id"]]
    assert [x.get("replaced", False) for x in stored["paragraphs"][:2]] == [True, True]


def test_replace_with_the_text_already_there_is_refused_and_not_logged(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    api = service[1]
    stored = api.engine.scans[out["scan_id"]]["passages"][p["id"]]["paragraphs"][0]
    stored["text"], stored["hash"] = "Short rewrite.", para_hash("Short rewrite.")  # the rewrite is in place already
    api.queue.jobs[stored["hash"]] = dict(api.queue.jobs[para["hash"]], hash=stored["hash"])
    before = ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8")
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": stored["hash"],
                                           "current_text": "Short rewrite.", "rewrite_index": 0})
    assert status == 409 and "already" in res["error"]
    assert ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8") == before


def test_prioritise_moves_a_weak_paragraph_into_the_queue(service, book_docx):
    base, api, eng, queue, _ = service
    status, out = _scan(base, book_docx)
    h = out["passages"][0]["paragraphs"][0]["hash"]
    assert call(base + "/prioritise", {"scan_id": out["scan_id"], "hash": h})[0] == 204


def test_claude_opt_in_needs_the_notice_and_a_key(service, monkeypatch):
    base = service[0]
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    status, out = call(base + "/settings", {"claude_opt_in": True})
    assert status == 400 and "notice" in out["error"]
    status, out = call(base + "/settings", {"claude_opt_in": True, "acknowledged_notice": True})
    assert status == 400 and "ANTHROPIC_API_KEY" in out["error"]
    status, s = call(base + "/settings")
    assert status == 200 and s["claude_opt_in"] is False and s["rewriter"] == "fake-model"
    assert "sent to Anthropic" in s["claude_notice"]


def test_a_bad_request_gets_a_plain_message(service):
    base = service[0]
    status, out = call(base + "/scan", {"paragraphs": [], "sensitivity": "loud"})
    assert status == 400 and out["error"]


def test_first_scan_waits_for_the_style_examples(service, book_docx):
    base, api, eng, queue, _ = service
    import threading, time

    api.samples = None

    def slow():
        time.sleep(0.5)
        from provenance.corpus import Sample
        api.samples = [Sample("A", "x", 2015, "An old note about fixing the gate before winter came.", 10)]

    api._loader = threading.Thread(target=slow)
    api._loader.start()
    status, out = _scan(base, book_docx)
    assert status == 200 and out["excerpts_ready"] is True and queue.excerpts


# ---------------------------------------------------------------- review fixes


def _opt_in(base, monkeypatch, excerpts):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    return call(base + "/settings", {"claude_opt_in": True, "acknowledged_notice": True, "send_excerpts_to_claude": excerpts})


def test_style_excerpts_never_go_to_claude_unless_ticked_even_after_a_rescan(service, book_docx, monkeypatch):
    from provenance.corpus import Sample

    base, api, eng, queue, _ = service
    api.samples = [Sample("A", "x", 2015, "An old note about fixing the gate before winter came.", 10)]
    assert _opt_in(base, monkeypatch, excerpts=False)[0] == 200
    _scan(base, book_docx)
    assert queue.excerpts == []
    assert _opt_in(base, monkeypatch, excerpts=True)[0] == 200
    _scan(base, book_docx)
    assert queue.excerpts


def test_replace_needs_a_saved_document(service, book_docx):
    base, api, eng, queue, home = service
    eng.passage_both = lambda texts: (0.10, -3.0) if "Short rewrite." in texts else (0.99, 5.0)
    status, out = _scan(base, book_docx, doc_path="")
    p = out["passages"][0]
    para = p["paragraphs"][0]
    queue.run_pending()
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": para["hash"],
                                           "current_text": para["text"], "rewrite_index": 0})
    assert status == 400 and "Save the document" in res["error"]


def test_a_rewrite_word_already_applied_from_the_card_is_recorded(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": para["hash"],
                                           "current_text": "Short rewrite.", "rewrite_index": 0, "applied": True})
    assert status == 200 and res["text"] == "Short rewrite."
    led = load_ledger(ledger_path("C:/books/draft.docx", home))
    assert [f for f in led["flags"] if f["status"] == "replaced"]
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": res["new_hash"],
                                           "current_text": "Something else.", "rewrite_index": 0, "applied": True})
    assert status != 200  # refused: nothing recorded for text that is not the suggestion


def test_the_ledger_remembers_the_document_path(service, book_docx):
    base, api, eng, queue, home = service
    _scan(base, book_docx, doc_path="C:/books/draft.docx")
    assert load_ledger(ledger_path("C:/books/draft.docx", home))["doc_path"] == "C:/books/draft.docx"


def test_progress_routes_carry_the_timer_figures(service, book_docx):
    base, api, eng, queue, _ = service
    assert call(base + "/scan-progress")[1]["phase"] == "idle"
    _scan(base, book_docx)
    status, sp = call(base + "/scan-progress")
    assert status == 200 and sp["phase"] == "done" and sp["total"] >= 1 and "elapsed" in sp
    queue.run_pending()
    status, p = call(base + "/progress")
    assert status == 200 and {"ready", "total", "elapsed", "seconds_per_paragraph", "running_for"} <= set(p)


def test_scan_returns_phrase_marks_with_offsets_in_word_paragraphs(service, book_docx):
    base, api, eng, queue, _ = service
    api.phrases = {"delve": {"label": "delve", "ratio": 16.7, "own_hits": 0, "ai_hits": 11}}
    word = [b.text for b in load(book_docx).blocks if b.part == "body"] + ["Here we delve into it."]
    body = {"docx_b64": base64.b64encode(book_docx.read_bytes()).decode(), "paragraphs": word, "sensitivity": "balanced", "doc_path": "C:/b/d.docx"}
    status, out = call(base + "/scan", body)
    assert status == 200 and out["phrases_ready"] is True
    hit = [h for h in out["phrases"] if h["phrase"] == "delve"]
    assert hit and hit[-1]["word_index"] == len(word) - 1 and (hit[-1]["start"], hit[-1]["length"]) == (8, 5)
    assert hit[-1]["ratio"] == 16.7 and hit[-1]["hash"]
    assert [a["text"] for a in hit[-1]["alternatives"]] == ["look", "dig", "explore"]  # ungraded: the list's order


def test_phrase_alternatives_skip_ones_common_in_ai_text(service, book_docx):
    base, api, eng, queue, _ = service
    api.phrases = {"delve": {"label": "delve", "ratio": 16.7, "own_hits": 0, "ai_hits": 11}}
    api.alt_grades = {"look": {"grade": "ai", "own_per_10k": 0.0, "ai_per_10k": 9.0},
                      "explore": {"grade": "yours", "own_per_10k": 4.0, "ai_per_10k": 1.0}}
    word = ["Here we Delve into it."]
    body = {"docx_b64": base64.b64encode(book_docx.read_bytes()).decode(), "paragraphs": word, "sensitivity": "balanced", "doc_path": "C:/b/d.docx"}
    status, out = call(base + "/scan", body)
    alts = out["phrases"][0]["alternatives"]
    assert [a["text"] for a in alts] == ["Explore", "Dig", "Get into"] and alts[0]["grade"] == "yours"


def test_keep_and_declare_are_recorded_and_remembered_on_rescan(service, book_docx):
    base, api, eng, queue, home = service
    status, out = _scan(base, book_docx)
    p = out["passages"][0]
    status, res = call(base + "/decide", {"scan_id": out["scan_id"], "passage_id": p["id"], "decision": "keep"})
    assert status == 200 and res["status"] == "kept"
    led = load_ledger(ledger_path("C:/books/draft.docx", home))
    f = next(f for f in led["flags"] if f["id"] == res["ledger_id"])
    assert f["status"] == "kept" and f["history"][-1]["event"] == "add-in: keep"
    status, res = call(base + "/decide", {"scan_id": out["scan_id"], "passage_id": p["id"], "decision": "disclose"})
    assert status == 200 and res["status"] == "disclosed"  # the author changed their mind: the latest answer stands
    status, again = _scan(base, book_docx)
    assert again["passages"][0]["decision"] == "disclosed"


def test_decide_refuses_an_unknown_answer_and_an_unsaved_document(service, book_docx):
    base, api, eng, queue, home = service
    status, out = _scan(base, book_docx)
    p = out["passages"][0]
    status, res = call(base + "/decide", {"scan_id": out["scan_id"], "passage_id": p["id"], "decision": "maybe"})
    assert status == 400
    status, out = _scan(base, book_docx, doc_path="")
    status, res = call(base + "/decide", {"scan_id": out["scan_id"], "passage_id": out["passages"][0]["id"], "decision": "keep"})
    assert status == 400 and "Save the document" in res["error"]
