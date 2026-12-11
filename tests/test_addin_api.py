"""The add-in service's API: scan, suggestions, prioritise, replace and settings, over a real local server."""

import base64
import json
import sys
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
    queue.vet = lambda *a: None  # these tests are about the replace flow; the vet has its own tests in test_addin_rewrite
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


def test_suggestion_states_answers_for_every_paragraph_in_one_request(service, book_docx):
    base, api, eng, queue, _ = service
    status, out = _scan(base, book_docx)
    hashes = {para["hash"] for p in out["passages"] for para in p["paragraphs"]}
    status, res = call(f"{base}/suggestion-states?scan_id={out['scan_id']}")
    assert status == 200 and set(res["states"]) == hashes and res["sends_text"] is False
    one = next(iter(res["states"].values()))
    assert set(one) == {"state", "ahead", "count", "refused"} and "rewrites" not in one


def test_suggestion_states_counts_ready_rewrites(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    status, res = call(f"{base}/suggestion-states?scan_id={out['scan_id']}")
    assert res["states"][para["hash"]]["state"] == "ready" and res["states"][para["hash"]]["count"] == 1


def test_suggestion_states_for_an_expired_scan_is_gone(service):
    status, out = call(f"{service[0]}/suggestion-states?scan_id=nope")
    assert status == 410


def test_scan_returns_the_thresholds_the_groups_are_cut_at(service, book_docx):
    base, api, eng, queue, _ = service
    status, out = _scan(base, book_docx)
    assert out["thresholds"] == {"strong": eng.threshold("strict"), "flag": eng.threshold("balanced"),
                                 "weak": 0.5 * eng.threshold("balanced")}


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


def test_rewrites_are_regraded_after_another_paragraph_of_the_passage_was_replaced(service, book_docx):
    base, api, eng, queue, home = service
    eng.passage_both = lambda texts: (0.99, 5.0 - 2 * sum(t == "Short rewrite." for t in texts))
    eng.logit_at = lambda p: 1.0
    status, out = _scan(base, book_docx)
    p = next(x for x in out["passages"] if len(x["paragraphs"]) >= 2)
    queue.run_pending()
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    _, s = call(f"{base}/suggestions?scan_id={out['scan_id']}&hash={second['hash']}")
    assert s["rewrites"][0]["toward"] == 0.5  # raw 5 -> 3, line at 1
    call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": first["hash"],
                             "current_text": first["text"], "rewrite_index": 0})
    _, s = call(f"{base}/suggestions?scan_id={out['scan_id']}&hash={second['hash']}")
    assert s["rewrites"][0]["toward"] == 1.0  # now measured from raw 3: 3 -> 1 reaches the line


def test_a_rewrite_that_no_longer_lowers_the_passage_drops_out_and_says_why(service, book_docx):
    base, api, eng, queue, home = service
    # one rewritten paragraph lowers the passage; a second adds nothing more
    eng.passage_both = lambda texts: (0.99, 3.0 if "Short rewrite." in texts else 5.0)
    eng.logit_at = lambda p: 1.0
    status, out = _scan(base, book_docx)
    p = next(x for x in out["passages"] if len(x["paragraphs"]) >= 2)
    queue.run_pending()
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": first["hash"],
                             "current_text": first["text"], "rewrite_index": 0})
    _, s = call(f"{base}/suggestions?scan_id={out['scan_id']}&hash={second['hash']}")
    assert s["rewrites"] == [] and "none lowers the passage further" in s["reason"]


def test_the_list_status_sees_rewrites_drop_out_after_another_paragraph_was_replaced(service, book_docx):
    base, api, eng, queue, home = service
    eng.passage_both = lambda texts: (0.99, 3.0 if "Short rewrite." in texts else 5.0)
    eng.logit_at = lambda p: 1.0
    status, out = _scan(base, book_docx)
    p = next(x for x in out["passages"] if len(x["paragraphs"]) >= 2)
    queue.run_pending()
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    _, st = call(f"{base}/suggestion-states?scan_id={out['scan_id']}")
    assert st["states"][second["hash"]]["count"] == 1
    call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": first["hash"],
                             "current_text": first["text"], "rewrite_index": 0})
    _, st = call(f"{base}/suggestion-states?scan_id={out['scan_id']}")
    assert st["states"][second["hash"]]["count"] == 0  # the badge must not say "1 rewrite ready" for one that no longer helps


def test_replace_still_works_after_a_listed_option_was_swapped_into_the_paragraph(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    api = service[1]
    first = para["text"].split()[0]
    api.alts = {"opening": ["plainly"]}
    swap = {"scan_id": out["scan_id"], "word_index": para["word_index"], "hash": para["hash"],
            "start": 0, "length": len(first), "phrase": "opening", "text": "plainly"}
    status, res = call(base + "/phrase-swap", swap)
    now = "plainly" + para["text"][len(first):]
    assert status == 200 and res["new_hash"] == para_hash(now) and res["paragraph"] == now
    status, res = call(base + "/replace", {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": para_hash(now),
                                           "current_text": now, "rewrite_index": 0})
    assert status == 200 and res["text"] == "Short rewrite."
    led = load_ledger(ledger_path("C:/books/draft.docx", home))
    assert [f for f in led["flags"] if f["status"] == "replaced"]


def test_phrase_swap_accepts_only_a_listed_option_and_the_scanned_text(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    service[1].alts = {"opening": ["plainly"]}
    first = para["text"].split()[0]
    swap = {"scan_id": out["scan_id"], "word_index": para["word_index"], "hash": para["hash"],
            "start": 0, "length": len(first), "phrase": "opening", "text": "Something an AI wrote"}
    assert call(base + "/phrase-swap", swap)[0] == 400  # not a listed option: a swap is never a way round the review log
    assert call(base + "/phrase-swap", {**swap, "text": "plainly", "hash": "stale"})[0] == 409
    assert call(base + "/phrase-swap", {**swap, "text": "; "})[0] == 200  # punctuation only: always allowed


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
    assert status == 400 and "API key" in out["error"]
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


def test_a_scan_gives_each_dash_the_punctuation_its_sentence_needs_first(service, book_docx):
    base, api, eng, queue, _ = service
    api.phrases = {"em_dash": {"label": "an em dash", "ratio": 9.0, "own_hits": 1, "ai_hits": 40}}
    word = ["He wanted one thing — money."]
    body = {"docx_b64": base64.b64encode(book_docx.read_bytes()).decode(), "paragraphs": word, "sensitivity": "balanced", "doc_path": "C:/b/d.docx"}
    alts = call(base + "/scan", body)[1]["phrases"][0]["alternatives"]
    assert [a["text"] for a in alts] == [": ", ", ", "; "] and "short ending" in alts[0]["why"]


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


def _wait(base, job, seconds=10):
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        status, res = call(f"{base}/phrase-suggest?job={job}")
        if res["state"] != "running":
            return res
        time.sleep(0.05)
    raise AssertionError("the suggestion job never finished")


def test_suggest_in_context_rewrites_the_sentence_and_drops_versions_that_keep_the_phrase(service, book_docx):
    base, api, eng, queue, home = service
    queue.factory = lambda t: (lambda prompt: "1. We look into it.\nWe delve into it.\n- Here we look at it.\n")
    word = [b.text for b in load(book_docx).blocks if b.part == "body"] + ["First part. Here we delve into it. Last part."]
    body = {"docx_b64": base64.b64encode(book_docx.read_bytes()).decode(), "paragraphs": word, "sensitivity": "balanced", "doc_path": "C:/b/d.docx"}
    status, out = call(base + "/scan", body)
    text = word[-1]
    status, res = call(base + "/phrase-suggest", {"scan_id": out["scan_id"], "word_index": len(word) - 1, "hash": para_hash(text),
                                                  "start": text.index("delve"), "length": 5, "phrase": "delve"})
    assert status == 200 and res["job"]
    done = _wait(base, res["job"])
    assert done["state"] == "ready" and done["sentence"] == "Here we delve into it."
    assert [v["text"] for v in done["versions"]] == ["We look into it.", "Here we look at it."]
    assert done["versions"][0]["paragraph"] == "First part. We look into it. Last part."
    assert done["versions"][0]["toward"] is None  # this paragraph is not in a flagged passage: not graded


def test_suggest_in_context_grades_versions_by_how_far_they_move_the_passage(service, book_docx):
    base, api, eng, queue, home = service
    eng.passage_both = lambda texts: (0.99, 5.0 - sum("Plain version." in t for t in texts))
    eng.logit_at = lambda p: 1.0
    queue.factory = lambda t: (lambda prompt: "Other version.\nPlain version.")
    status, out = _scan(base, book_docx)
    p = out["passages"][0]
    para = p["paragraphs"][0]
    status, res = call(base + "/phrase-suggest", {"scan_id": out["scan_id"], "word_index": para["word_index"], "hash": para["hash"],
                                                  "start": 0, "length": 3, "phrase": "nothing-marked"})
    done = _wait(base, res["job"])
    assert [(v["text"], v["toward"]) for v in done["versions"]] == [("Plain version.", 0.25), ("Other version.", 0.0)]
    # Use: the sentence goes in, the passage moves, and the review log counts a sentence
    status, used = call(base + "/phrase-replace", {"scan_id": out["scan_id"], "job": res["job"], "index": 0, "current_text": para["text"]})
    assert status == 200 and used["paragraph"].startswith("Plain version.") and used["progress"] == 0.25
    led = load_ledger(ledger_path("C:/books/draft.docx", home))
    assert led["edits"][-1]["unit"] == "sentence" and led["edits"][-1]["words"] == 2
    from provenance.remediate import disclosure_markdown

    assert "1 sentence(s), about 2 words, contain text swapped in" in disclosure_markdown(led, "draft.docx", "0" * 64)
    status, again = call(base + "/phrase-replace", {"scan_id": out["scan_id"], "job": res["job"], "index": 0, "current_text": para["text"]})
    assert status == 409  # the paragraph is no longer what the suggestion was written for


def test_suggest_in_context_refuses_a_paragraph_changed_since_the_scan(service, book_docx):
    base, api, eng, queue, home = service
    status, out = _scan(base, book_docx)
    status, res = call(base + "/phrase-suggest", {"scan_id": out["scan_id"], "word_index": 0, "hash": "not-it", "start": 0, "length": 3, "phrase": "x"})
    assert status == 409


def test_model_descriptors_say_speed_and_strength():
    from provenance.addin.api import model_descriptors
    assert model_descriptors("tiny:1b", 1.3e9, "1.2B") == ["fastest", "weaker"]
    assert model_descriptors("qwen2.5:7b", 4.7e9, "7.6B") == ["fast", "moderate"]
    assert model_descriptors("phi4:latest", 9.1e9, "14.7B") == ["slowest", "stronger"]
    assert model_descriptors("qwen2.5-coder:latest", 4.7e9, "7.6B") == ["fast", "moderate", "made for code, not prose"]
    assert model_descriptors("odd:model", 0, "") == []


def test_models_lists_installed_ones_with_descriptors(service):
    base, api, *_ = service
    api.model_lister = lambda: [{"name": "qwen2.5:7b", "size": 4.7e9, "parameter_size": "7.6B"},
                                {"name": "phi4:latest", "size": 9.1e9, "parameter_size": "14.7B"}]
    status, out = call(base + "/models")
    assert status == 200 and out["current"] == "fake-model"
    assert [m["name"] for m in out["models"] if m["kind"] == "local"] == ["qwen2.5:7b", "phi4:latest"]
    assert out["models"][0]["label"] == "qwen2.5:7b · 4.7 GB · fast · moderate"


def test_models_says_why_when_ollama_is_not_running(service):
    from provenance.aigen import OllamaError
    base, api, *_ = service

    def down():
        raise OllamaError("cannot reach Ollama")
    api.model_lister = down
    status, out = call(base + "/models")
    assert status == 200 and not [m for m in out["models"] if m["kind"] == "local"] and "Ollama" in out["error"]


def test_claude_models_are_in_the_rewriter_list(service):
    base, api, *_ = service
    api.model_lister = lambda: [{"name": "qwen2.5:7b", "size": 4.7e9, "parameter_size": "7.6B"}]
    out = call(base + "/models")[1]
    claude = [m for m in out["models"] if m["kind"] == "claude"]
    assert [m["name"] for m in claude] == ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
    assert all("sends text to Anthropic" in m["label"] for m in claude)
    assert out["models"][0]["kind"] == "local"


def test_choosing_claude_needs_the_caveats_confirmed_and_a_key_once(service, monkeypatch):
    base, api, eng, queue, home = service
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    status, out = call(base + "/settings", {"rewriter": "claude-sonnet-5-5"})
    assert status == 400 and "confirm" in out["error"].lower()
    status, out = call(base + "/settings", {"rewriter": "claude-sonnet-5-5", "acknowledged_notice": True})
    assert status == 400 and "API key" in out["error"]
    status, s = call(base + "/settings", {"rewriter": "claude-sonnet-5-5", "acknowledged_notice": True, "api_key": " sk-ant-test-not-real-9876 "})
    assert status == 200 and s["rewriter"] == "claude-sonnet-5-5" and s["has_api_key"] and s["key_hint"] == "9876"
    assert queue.on_request_only and "only when you" in s["claude_notice"]  # Claude writes only what the author asks for
    assert "sk-ant" not in json.dumps(s)  # the key itself never comes back to the panel
    # a restarted service still has the key, and a second switch to Claude needs no key
    api2 = Api(eng, queue, home=home, samples=[])
    assert api2.api_key == "sk-ant-test-not-real-9876" or sys.platform != "win32"
    status, s = call(base + "/settings", {"rewriter": "qwen2.5:7b"})
    assert s["rewriter"] == "qwen2.5:7b" and s["claude_opt_in"] is False
    assert not queue.on_request_only
    status, s = call(base + "/settings", {"rewriter": "claude-haiku-5-5", "acknowledged_notice": True})
    assert status == 200 and s["rewriter"] == "claude-haiku-5-5"


def test_a_rejected_key_is_asked_for_again(service, monkeypatch):
    from provenance.aigen import ClaudeKeyError
    base, api, *_ = service
    api.api_key = "sk-ant-old"
    api._key_rejected(ClaudeKeyError("Anthropic refused the API key (401)"))
    s = call(base + "/settings")[1]
    assert s["key_rejected"] is True
    s = call(base + "/settings", {"api_key": "sk-ant-new-key-not-real-5555"})[1]
    assert s["key_rejected"] is False and s["key_hint"] == "5555"


def test_claude_caveats_name_the_token_cost(service):
    s = call(service[0] + "/settings")[1]
    assert "API tokens" in s["claude_notice"]


def test_claude_token_use_is_counted_per_request_without_any_text(service, monkeypatch):
    import io
    import provenance.aigen as aigen
    base, api, eng, queue, home = service
    reply = {"content": [{"type": "text", "text": "A plain rewrite."}], "usage": {"input_tokens": 1200, "output_tokens": 300}}
    real = urllib.request.urlopen

    def fake(req, *a, **k):  # only the call to Anthropic is faked; the panel's calls to the service are real
        if "anthropic.com" in getattr(req, "full_url", str(req)):
            return io.BytesIO(json.dumps(reply).encode())
        return real(req, *a, **k)
    monkeypatch.setattr(aigen.urllib.request, "urlopen", fake)
    api.api_key = "sk-ant-test-not-real-0000"
    complete = api._claude_factory("claude-haiku-5-5")(0.8)
    assert complete("Rewrite this private sentence.") == "A plain rewrite."
    complete("Another private sentence.")
    log = (home / "claude_usage.jsonl").read_text(encoding="utf-8")
    assert "private" not in log and "sk-ant" not in log
    u = call(base + "/settings")[1]["claude_usage"]
    assert u["requests"] == 2 and u["input_tokens"] == 2400 and u["output_tokens"] == 600
    assert u["by_model"]["claude-haiku-5-5"] == {"requests": 2, "input_tokens": 2400, "output_tokens": 600}


def test_a_claude_rewrite_leaves_room_to_think_and_still_write(service, monkeypatch):
    # Claude 5.5 models think before answering and the thinking counts toward max_tokens: at 900 Haiku spent it all
    # thinking and wrote nothing, so a rewrite asks for little thinking and leaves room for the text
    import io
    import provenance.aigen as aigen
    base, api, eng, queue, home = service
    sent, real = [], urllib.request.urlopen

    def fake(req, *a, **k):
        if "anthropic.com" in getattr(req, "full_url", str(req)):
            sent.append(json.loads(req.data))
            return io.BytesIO(json.dumps({"content": [{"type": "text", "text": "A plain rewrite."}], "usage": {}}).encode())
        return real(req, *a, **k)
    monkeypatch.setattr(aigen.urllib.request, "urlopen", fake)
    api.api_key = "sk-ant-test-not-real-0000"
    api._claude_factory("claude-haiku-5-5")(0.7)("Rewrite this.")
    assert sent[0]["max_tokens"] >= 4000 and sent[0]["output_config"] == {"effort": "low"}


def test_a_reply_that_ran_out_of_room_says_so_instead_of_coming_back_empty(monkeypatch):
    import io
    import provenance.aigen as aigen
    reply = {"content": [{"type": "thinking", "thinking": ""}], "stop_reason": "max_tokens", "usage": {"output_tokens": 900}}
    monkeypatch.setattr(aigen.urllib.request, "urlopen", lambda req, *a, **k: io.BytesIO(json.dumps(reply).encode()))
    with pytest.raises(RuntimeError, match="ran out of room"):
        aigen.claude_http_completer("claude-haiku-5-5", "sk-ant-test-not-real-0000")("Rewrite this.")


def test_the_service_lets_the_queue_see_the_marked_stock_phrases(service):
    api = service[1]
    api.phrases = {"moreover": {"label": "moreover", "ratio": 9.0, "own_hits": 0, "ai_hits": 30}}
    assert [h["phrase"] for h in api.queue.phrase_finder("Moreover, it rained.")] == ["moreover"]


# ---------------------------------------------------------------- a Replace is graded against the passage as it is in Word now


def _two_paragraph_passage(service, book_docx):
    """A scan with a passage of two or more paragraphs, rewrites written. The fake raw score is 5; "Short rewrite."
    anywhere in the passage takes 2 off, unless a paragraph says "Everything changed", which swamps it; each paragraph
    saying "Mildly edited" takes 0.5 off."""
    base, api, eng, queue, home = service

    def both(texts):
        raw = 5.0
        if "Short rewrite." in texts and not any(t.startswith("Everything changed") for t in texts):
            raw -= 2.0
        raw -= 0.5 * sum(t.startswith("Mildly edited") for t in texts)
        return 0.99 if raw > 4 else 0.97 if raw > 2.6 else 0.96, raw

    eng.passage_both = both
    eng.logit_at = lambda p: 1.0
    status, out = _scan(base, book_docx)
    p = next(x for x in out["passages"] if len(x["paragraphs"]) >= 2)
    queue.run_pending()
    return base, api, eng, home, out, p


def _replace_body(out, p, para, **extra):
    return {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": para["hash"], "current_text": para["text"],
            "rewrite_index": 0, **extra}


def test_a_replace_is_graded_against_the_passage_as_it_is_now(service, book_docx):
    base, api, eng, home, out, p = _two_paragraph_passage(service, book_docx)
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    stored = api.engine.scans[out["scan_id"]]["passages"][p["id"]]
    texts_before = list(stored["texts"])
    log_before = ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8")
    status, res = call(base + "/replace", _replace_body(out, p, first,
                       passage_now={str(second["pos"]): "Everything changed here, in my own words."}))
    assert status == 409 and "Your edits elsewhere in this passage" in res["error"] and res["rescan_passage"] is True
    assert ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8") == log_before
    assert stored["texts"] == texts_before and not stored["paragraphs"][0].get("replaced")


def test_a_replace_after_a_harmless_neighbour_edit_scores_the_passage_as_it_is(service, book_docx):
    base, api, eng, home, out, p = _two_paragraph_passage(service, book_docx)
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    stored = api.engine.scans[out["scan_id"]]["passages"][p["id"]]
    edited = "Mildly edited by me since the scan."
    expected = list(stored["texts"])
    expected[first["pos"]], expected[second["pos"]] = "Short rewrite.", edited
    # the target's own entry in passage_now is ignored: current_text speaks for it
    status, res = call(base + "/replace", _replace_body(out, p, first,
                       passage_now={str(second["pos"]): edited, str(first["pos"]): "not used"}))
    assert status == 200
    assert res["score"] == round(eng.passage_score(expected), 3)
    assert stored["texts"] == expected
    led = load_ledger(ledger_path("C:/books/draft.docx", home))
    event = next(f for f in led["flags"] if f["status"] == "replaced")["history"][-1]
    now = list(expected)
    now[first["pos"]] = first["text"]
    assert event["score_before"] == round(eng.passage_score(now), 3) and event["score_after"] == res["score"]


# ---------------------------------------------------------------- scan one passage again


def _rescan_passage(base, out, p, now):
    return call(base + "/rescan-passage", {"scan_id": out["scan_id"], "passage_id": p["id"], "passage_now": now})


def test_scanning_a_passage_again_scores_the_text_as_it_is_now(service, book_docx):
    base, api, eng, home, out, p = _two_paragraph_passage(service, book_docx)
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    stored = api.engine.scans[out["scan_id"]]["passages"][p["id"]]
    edited = "Mildly edited by me since the scan, and it mentions we delve into things."
    expected = list(stored["texts"])
    expected[second["pos"]] = edited
    api.phrases = {"delve": {"label": "delve", "ratio": 16.7, "own_hits": 0, "ai_hits": 11}}
    log_before = ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8")
    status, res = _rescan_passage(base, out, p, {str(second["pos"]): edited, str(first["pos"]): first["text"]})
    assert status == 200
    got = res["passage"]
    assert got["id"] == p["id"] and got["score"] == round(eng.passage_score(expected), 3) and got["group"] == "strong"
    assert got["reasons"] == [] and got["tip"] == "" and got["progress"] is not None
    changed = next(x for x in got["paragraphs"] if x["old_hash"] == second["hash"])
    assert changed["hash"] == para_hash(edited) and changed["text"] == edited and changed["replaced"] is False
    assert {"pos", "key", "drop", "toward"} <= set(changed)
    same = next(x for x in got["paragraphs"] if x["old_hash"] == first["hash"])
    assert same["hash"] == first["hash"]
    hit = next(h for h in res["phrases"] if h["phrase"] == "delve")
    assert hit["pos"] == second["pos"] and hit["hash"] == para_hash(edited) and "word_index" not in hit and hit["alternatives"]
    assert stored["texts"] == expected and stored["paragraphs"][1]["hash"] == para_hash(edited)
    assert ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8") == log_before  # your edits are not logged
    # the new text is queued by the usual rules, and phrase features accept it
    assert api.queue.get(para_hash(edited))["state"] in ("pending", "on_request")
    assert api.engine.scans[out["scan_id"]]["word_paragraphs"][second["word_index"]] == edited


def test_scanning_a_passage_again_leaves_the_scan_progress_alone(service, book_docx):
    base, api, eng, home, out, p = _two_paragraph_passage(service, book_docx)
    before = eng.scan_progress()
    status, _ = _rescan_passage(base, out, p, {str(p["paragraphs"][1]["pos"]): "Mildly edited."})
    after = eng.scan_progress()
    assert status == 200 and after["phase"] == "done" and (after["done"], after["total"]) == (before["done"], before["total"])
    assert _rescan_passage(base, out, {"id": "nope"}, {})[0] == 404
    assert call(base + "/rescan-passage", {"scan_id": "nope", "passage_id": p["id"], "passage_now": {}})[0] == 410


def test_a_ready_rewrite_is_graded_again_after_its_passage_is_scanned_again(service, book_docx, tmp_path):
    base, api, eng, home, out, p = _two_paragraph_passage(service, book_docx)
    first, second = p["paragraphs"][0], p["paragraphs"][1]

    def toward(scan, h):
        _, s = call(f"{base}/suggestions?scan_id={scan}&hash={h}")
        return s["rewrites"][0]["toward"]

    assert toward(out["scan_id"], first["hash"]) == 0.5  # raw 5 -> 3, line at 1
    _rescan_passage(base, out, p, {str(second["pos"]): "Mildly edited " + second["text"]})
    assert toward(out["scan_id"], first["hash"]) == 0.57  # now from raw 4.5 -> 2.5
    # a full scan of a document with that paragraph edited again grades them again too
    from docx import Document

    d = Document(book_docx)
    next(x for x in d.paragraphs if x.text == second["text"]).text = "Mildly edited twice " + second["text"]
    third = next(x for x in p["paragraphs"][2:] if True) if len(p["paragraphs"]) > 2 else None
    if third is not None:
        next(x for x in d.paragraphs if x.text == third["text"]).text = "Mildly edited too " + third["text"]
    path = tmp_path / "edited.docx"
    d.save(path)
    status, again = _scan(base, path)
    assert status == 200
    assert toward(again["scan_id"], first["hash"]) == (0.67 if third is not None else 0.57)


# ---------------------------------------------------------------- rewrites for a whole passage


def _drafts_shorten(service, book_docx, on_request=False):
    """Each draft is its paragraph's first three words. The raw score is 5, less 2.5 for each such draft in the passage
    (the line is at raw 1), so two of them get a passage under it. A paragraph saying "Everything changed" swamps them."""
    base, api, eng, queue, home = service
    written = []

    def reply(prompt):
        text = " ".join(prompt.rsplit("PASSAGE:", 1)[1].split()[:3])
        written.append(text)
        return text

    queue.factory = lambda t: reply

    def both(texts):
        shorts = 0 if any(t.startswith("Everything changed") for t in texts) else sum(len(t.split()) == 3 for t in texts)
        raw = 5.0 - 2.5 * shorts
        return (0.99 if raw > 1 else 0.10), raw

    eng.passage_both = both
    eng.logit_at = lambda p: 1.0
    queue.on_request_only = on_request
    status, out = _scan(base, book_docx)
    p = next(x for x in out["passages"] if len(x["paragraphs"]) >= 2)
    return base, api, queue, home, out, p, written


def _passage_read(base, out, p, **extra):
    query = "".join(f"&{k}={v}" for k, v in extra.items())
    return call(f"{base}/passage-rewrites?scan_id={out['scan_id']}&passage_id={p['id']}{query}")


def _set_body(out, p, offer, **extra):
    now = {str(x["pos"]): x["text"] for x in p["paragraphs"]}
    return {"scan_id": out["scan_id"], "passage_id": p["id"], "source": "combo", "expect": [c["hash"] for c in offer["paragraphs"]],
            "drafts": [c["text"] for c in offer["paragraphs"]], "passage_now": now, **extra}


def test_asking_for_a_passage_queues_every_paragraph_without_drafts_in_page_order(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx, on_request=True)
    hashes = [x["hash"] for x in p["paragraphs"]]
    status, pr = _passage_read(base, out, p)
    assert status == 200 and (pr["written"], pr["total"], pr["to_write"]) == (0, len(hashes), hashes)
    assert pr["combo"] is None and pr["whole"] is None and pr["busy"] is None and pr["sends_text"] is True
    assert call(base + "/prioritise-passage", {"scan_id": out["scan_id"], "passage_id": p["id"]}) == (200, {"queued": len(hashes)})
    _, pr = _passage_read(base, out, p)
    assert pr["busy"]["state"] == "pending" and pr["to_write"] == []
    queue.run_pending()
    assert list(dict.fromkeys(written)) == [" ".join(x["text"].split()[:3]) for x in p["paragraphs"]]  # only these, in order
    assert call(base + "/prioritise-passage", {"scan_id": "nope", "passage_id": p["id"]})[0] == 410


def test_the_passage_read_offers_combined_drafts_once_its_paragraphs_are_written(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    queue.run_pending()
    status, pr = _passage_read(base, out, p)
    assert pr["written"] == pr["total"] == len(p["paragraphs"]) and pr["busy"] is None
    offer = pr["combo"]
    assert len(offer["paragraphs"]) == 2 and offer["reaches"] == "line" and offer["score"] == 0.1
    # a dismissed paragraph is left alone
    first = offer["paragraphs"][0]["hash"]
    _, without = _passage_read(base, out, p, dismissed=first)
    assert without["total"] == len(p["paragraphs"]) - 1
    assert without["combo"] is None or first not in [c["hash"] for c in without["combo"]["paragraphs"]]
    # an answer for the passage ends the offer
    call(base + "/decide", {"scan_id": out["scan_id"], "passage_id": p["id"], "decision": "keep"})
    assert _passage_read(base, out, p)[1]["combo"] is None


def test_a_paragraph_edited_in_word_is_left_out_of_the_passage_offers(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    queue.run_pending()
    first, second = p["paragraphs"][0], p["paragraphs"][1]
    status, _ = call(base + "/replace", _replace_body(out, p, first, passage_now={str(second["pos"]): "Edited by me since the scan."}))
    assert status == 200
    pr = _passage_read(base, out, p)[1]
    assert pr["total"] == len(p["paragraphs"]) - 2  # the one replaced, and the one edited: neither can be swapped
    assert pr["combo"] is None or second["hash"] not in [c["hash"] for c in pr["combo"]["paragraphs"]]
    _whole_replies(queue)
    call(base + "/rewrite-passage", {"scan_id": out["scan_id"], "passage_id": p["id"]})
    queue.run_pending()
    offer = _passage_read(base, out, p)[1]["whole"]["offer"]
    assert offer is None or second["hash"] not in [c["hash"] for c in offer["paragraphs"]]


def test_a_set_replace_checks_then_logs_only_after_word_succeeded(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    queue.run_pending()
    offer = _passage_read(base, out, p)[1]["combo"]
    log = ledger_path("C:/books/draft.docx", home)
    before = log.read_text(encoding="utf-8")
    status, checked = call(base + "/replace-set", _set_body(out, p, offer))
    assert status == 200 and [x["hash"] for x in checked["paragraphs"]] == [c["hash"] for c in offer["paragraphs"]]
    assert [x["text"] for x in checked["paragraphs"]] == [c["text"] for c in offer["paragraphs"]]
    assert log.read_text(encoding="utf-8") == before  # nothing is recorded until Word has made the changes
    done = {"scan_id": out["scan_id"], "passage_id": p["id"], "token": checked["token"]}
    status, res = call(base + "/replace-set-done", done)
    assert status == 200 and res["score"] == 0.1 and res["clears"] is True and res["progress"] == 1.0 and res["group"] is None
    assert [x["new_hash"] for x in res["paragraphs"]] == [para_hash(c["text"]) for c in offer["paragraphs"]]
    events = [e for f in load_ledger(log)["flags"] for e in f.get("history", []) if e["event"] == "replaced"]
    assert [(e["before_hash"], e["score_before"], e["score_after"], e["words"]) for e in events] == [
        (c["hash"], 0.99, 0.1, 3) for c in offer["paragraphs"]]
    stored = api.engine.scans[out["scan_id"]]["passages"][p["id"]]
    swapped = [x for x in stored["paragraphs"] if x.get("replaced")]
    assert [x["hash"] for x in swapped] == [x["new_hash"] for x in res["paragraphs"]] and stored["group"] == "cleared"
    assert call(base + "/replace-set-done", done)[0] == 409  # a token is used once


def test_a_set_replace_refuses_when_one_paragraph_changed_and_replaces_none(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    queue.run_pending()
    offer = _passage_read(base, out, p)[1]["combo"]
    before = ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8")
    body = _set_body(out, p, offer)
    pos = str(offer["paragraphs"][1]["pos"])
    body["passage_now"][pos] += " I edited this one."
    status, res = call(base + "/replace-set", body)
    assert status == 409 and "changed since the scan" in res["error"]
    del body["passage_now"][pos]
    assert call(base + "/replace-set", body)[0] == 409  # nor one that was not sent
    assert ledger_path("C:/books/draft.docx", home).read_text(encoding="utf-8") == before


def test_a_set_replace_refuses_when_the_offer_changed_since_it_was_shown(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    queue.run_pending()
    offer = _passage_read(base, out, p)[1]["combo"]
    body = _set_body(out, p, offer)
    body["drafts"] = ["some other text"] + body["drafts"][1:]
    status, res = call(base + "/replace-set", body)
    assert status == 409 and "offer changed" in res["error"]
    fewer = {"paragraphs": offer["paragraphs"][:1]}
    assert call(base + "/replace-set", _set_body(out, p, fewer))[0] == 409


def test_a_set_replace_is_graded_against_the_passage_as_it_is_now(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    queue.run_pending()
    offer = _passage_read(base, out, p)[1]["combo"]
    if len(p["paragraphs"]) == len(offer["paragraphs"]):  # give the passage a neighbour outside the set
        stored = api.engine.scans[out["scan_id"]]["passages"][p["id"]]
        stored["texts"].append("A neighbour that no draft touches.")
    pos = len(api.engine.scans[out["scan_id"]]["passages"][p["id"]]["texts"]) - 1
    offer = _passage_read(base, out, p)[1]["combo"]
    outside = next(i for i in range(pos, -1, -1) if i not in [c["pos"] for c in offer["paragraphs"]])
    body = _set_body(out, p, offer)
    body["passage_now"][str(outside)] = "Everything changed in the neighbour."
    status, res = call(base + "/replace-set", body)
    assert status == 409 and "Your edits elsewhere" in res["error"] and res["rescan_passage"] is True


def test_the_list_states_say_which_passages_have_a_passage_rewrite_ready(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    url = f"{base}/suggestion-states?scan_id={out['scan_id']}"
    assert call(url)[1]["passages"] == {}
    queue.run_pending()
    api.combine_pending()  # what the service does in the background as paragraphs finish
    res = call(url)[1]
    assert res["passages"][p["id"]] == "ready" and res["combining"] is False
    # the same document scanned again: the offer is already known
    _, again = _scan(base, book_docx)
    assert call(f"{base}/suggestion-states?scan_id={again['scan_id']}")[1]["passages"][p["id"]] == "ready"
    # with nothing worked out yet, a poll never scores: it says it is working, and the next one has it
    api.combos.clear()
    first = call(url)[1]
    assert first["passages"] == {} and first["combining"] is True
    api.combine_pending()
    assert call(url)[1]["passages"][p["id"]] == "ready"


def test_an_offer_that_cannot_be_worked_out_does_not_keep_the_pane_polling(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    queue.run_pending()
    api.combos.clear()
    url = f"{base}/suggestion-states?scan_id={out['scan_id']}"
    api.engine.passage_both = lambda texts: (_ for _ in ()).throw(RuntimeError("the detector fell over"))
    assert call(url)[1]["combining"] is True
    api.combine_pending()
    assert call(url)[1]["combining"] is False


def _whole_replies(queue, keep_first=False):
    """A whole-passage reply cuts each paragraph to three words (``keep_first`` returns the first one unchanged)."""
    asked = []

    def reply(prompt):
        asked.append(prompt)
        parts = prompt.rsplit("PASSAGE:\n", 1)[1].split("\n\n")
        return "\n\n".join(x if keep_first and i == 0 else " ".join(x.split()[:3]) for i, x in enumerate(parts))

    queue.factory = lambda t: reply
    return asked


def test_rewrite_passage_then_replace_set_with_source_whole(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx, on_request=True)
    asked = _whole_replies(queue)
    status, _ = call(base + "/rewrite-passage", {"scan_id": out["scan_id"], "passage_id": p["id"]})
    assert status == 200 and _passage_read(base, out, p)[1]["whole"]["state"] == "pending"
    queue.run_pending()
    assert len(asked) == 1 and all(x["text"] in asked[0] for x in p["paragraphs"])
    pr = _passage_read(base, out, p)[1]
    offer = pr["whole"]["offer"]
    assert pr["whole"]["state"] == "ready" and len(offer["paragraphs"]) == len(p["paragraphs"]) and offer["reaches"] == "line"
    api.combine_pending()
    assert call(f"{base}/suggestion-states?scan_id={out['scan_id']}")[1]["passages"][p["id"]] == "ready"
    # scanned again (or after a restart), the draft on disk is found without writing or sending anything
    queue.jobs.clear()
    _, again = _scan(base, book_docx)
    queue.run_pending()
    assert _passage_read(base, again, p)[1]["whole"]["offer"]["paragraphs"] == offer["paragraphs"] and len(asked) == 1
    status, checked = call(base + "/replace-set", _set_body(again, p, offer, source="whole"))
    assert status == 200
    status, res = call(base + "/replace-set-done", {"scan_id": again["scan_id"], "passage_id": p["id"], "token": checked["token"]})
    assert status == 200 and len(res["paragraphs"]) == len(p["paragraphs"])


def test_the_whole_passage_offer_leaves_out_unchanged_paragraphs(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx, on_request=True)
    stored = api.engine.scans[out["scan_id"]]["passages"][p["id"]]
    _whole_replies(queue, keep_first=True)
    api.engine.passage_both = lambda texts: (0.10, 0.5) if sum(len(t.split()) == 3 for t in texts) else (0.99, 5.0)
    call(base + "/rewrite-passage", {"scan_id": out["scan_id"], "passage_id": p["id"]})
    queue.run_pending()
    offer = _passage_read(base, out, p)[1]["whole"]["offer"]
    assert [c["hash"] for c in offer["paragraphs"]] == [x["hash"] for x in stored["paragraphs"][1:]]
    # one that does not help enough is not offered, says so, and asking again writes it afresh
    api.engine.passage_both = lambda texts: (0.99, 5.0)
    api.combos.clear()
    whole = _passage_read(base, out, p)[1]["whole"]
    assert whole["offer"] is None and "did not lower" in whole["reason"]
    call(base + "/rewrite-passage", {"scan_id": out["scan_id"], "passage_id": p["id"]})
    assert _passage_read(base, out, p)[1]["whole"]["state"] == "pending"


# ---------------------------------------------------------------- Create rewrites for all


def _all_status(base, out):
    return call(f"{base}/all-status?scan_id={out['scan_id']}")


def test_create_all_is_refused_under_claude(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx, on_request=True)
    status, res = _all_status(base, out)
    assert res["offered"] is False and res["to_write"] > 0
    status, res = call(base + "/create-all", {"scan_id": out["scan_id"]})
    assert status == 400 and "only with the rewriter on this PC" in res["error"]
    queue.run_pending()
    assert written == []


def test_create_all_sends_nothing_when_claude_is_chosen_while_it_is_counting(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    count = api._unwritten

    def switched_meanwhile(stored):
        found = count(stored)
        queue.set_rewriter(queue.factory, "claude-sonnet-5-5", on_request_only=True)
        return found

    api._unwritten = switched_meanwhile
    status, res = call(base + "/create-all", {"scan_id": out["scan_id"]})
    assert status == 400 and "only with the rewriter on this PC" in res["error"]
    queue.run_pending()
    assert written == []


def test_a_button_that_said_it_stays_on_this_pc_sends_nothing_once_claude_is_chosen(service, book_docx):
    # a second pane, or one drawn before the switch, can still show "on this PC"
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx, on_request=True)
    ids = {"scan_id": out["scan_id"], "passage_id": p["id"]}
    asks = [("/prioritise-passage", ids), ("/rewrite-passage", ids),
            ("/prioritise", {"scan_id": out["scan_id"], "hash": p["paragraphs"][0]["hash"]}),
            ("/phrase-suggest", {"scan_id": out["scan_id"], "word_index": p["paragraphs"][0]["word_index"],
                                 "hash": p["paragraphs"][0]["hash"], "start": 0, "length": 3, "phrase": "x"})]
    for path, body in asks:
        status, res = call(base + path, {**body, "leaves_pc": False})
        assert status == 409 and res["rewriter_changed"] is True and "Claude" in res["error"], path
    queue.run_pending()
    assert written == []
    assert call(base + "/prioritise-passage", {**ids, "leaves_pc": True})[0] == 200  # told, and asked: it goes
    queue.run_pending()
    assert written


def test_all_status_counts_only_paragraphs_with_nothing_on_disk(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    stored = api.engine.scans[out["scan_id"]]
    total = len({x["hash"] for q in stored["passages"].values() for x in q["paragraphs"]})
    status, res = _all_status(base, out)
    assert res == {"to_write": total, "offered": True, "seconds_per_paragraph": None,
                   "run": {"state": "idle", "done": 0, "total": 0, "doc": "", "reason": "", "elapsed": None, "left": None}}
    status, run = call(base + "/create-all", {"scan_id": out["scan_id"]})
    assert status == 200 and (run["state"], run["total"], run["doc"]) == ("running", total, "C:/books/draft.docx")
    status, run = call(base + "/stop-all", {})
    assert run["state"] == "stopped"
    queue.jobs.clear()  # a fresh service: the drafts on disk are still not counted
    _, again = _scan(base, book_docx)
    queue.run_pending()
    queue.jobs.clear()
    _, again = _scan(base, book_docx)
    left = _all_status(base, again)[1]
    assert left["to_write"] < total
    # a passage the author answered for is not written
    call(base + "/decide", {"scan_id": again["scan_id"], "passage_id": p["id"], "decision": "keep"})
    assert _all_status(base, again)[1]["to_write"] <= left["to_write"]


def test_a_scan_during_a_run_drops_paragraphs_no_longer_in_the_document(service, book_docx, tmp_path):
    from docx import Document

    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    call(base + "/create-all", {"scan_id": out["scan_id"]})
    total = queue.run_status()["total"]
    d = Document(book_docx)
    gone = p["paragraphs"][0]
    next(x for x in d.paragraphs if x.text == gone["text"]).text = "Rewritten by hand. " + gone["text"]
    path = tmp_path / "edited.docx"
    d.save(path)
    _scan(base, path)
    assert queue.run_status()["total"] == total - 1 and queue.get(gone["hash"])["state"] == "on_request"


def test_scanning_a_passage_again_during_a_run_drops_its_old_paragraphs(service, book_docx):
    base, api, queue, home, out, p, written = _drafts_shorten(service, book_docx)
    call(base + "/create-all", {"scan_id": out["scan_id"]})
    total = queue.run_status()["total"]
    gone = p["paragraphs"][0]
    _rescan_passage(base, out, p, {str(gone["pos"]): "Rewritten by hand. " + gone["text"]})
    assert queue.run_status()["total"] == total - 1 and queue.get(gone["hash"])["state"] == "on_request"


def test_a_scan_says_how_long_it_waited_for_the_style_examples(service, book_docx):
    base, api, eng, queue, _ = service
    now = [0.0]
    eng.clock = lambda: now[0]

    class Loader:
        def is_alive(self):
            return True

        def join(self, timeout=None):
            now[0] += 25

    api._loader = Loader()
    status, out = _scan(base, book_docx)
    assert status == 200 and out["timings"] == {"analyzing": 0.0, "loading": 25.0}


def _queued_behind_another(service, book_docx):
    """A scan with something else already asked for, ahead of every paragraph of the scan."""
    base, api, eng, queue, _ = service
    status, out = _scan(base, book_docx)
    queue.enqueue([{"group": "strong", "window": 0, "score": 0.9, "texts": ["Another."],
                    "paragraphs": [{"hash": "other", "text": "Another.", "pos": 0, "key": True}]}], cutoff=0.3)
    queue.prioritise("other")
    p = next(p for p in out["passages"] if p["group"] in ("strong", "mild") and len(p["paragraphs"]) > 1)
    return base, queue, out, p


def test_a_waiting_paragraph_is_moved_to_next_in_line(service, book_docx):
    base, queue, out, p = _queued_behind_another(service, book_docx)
    h = p["paragraphs"][0]["hash"]
    queue.prioritise(h)
    where = f"{base}/suggestions?scan_id={out['scan_id']}&hash={h}"
    assert call(where)[1]["move"] == {"left": None}
    assert call(base + "/next-in-line", {"scan_id": out["scan_id"], "hash": h}) == (200, {"moved": 1})
    s = call(where)[1]
    assert (s["ahead"], s["move"]) == (0, None) and queue.get("other")["ahead"] == 1
    assert call(base + "/next-in-line", {"scan_id": out["scan_id"], "hash": "nope"})[0] == 404
    assert call(base + "/next-in-line", {"scan_id": "nope", "hash": h})[0] == 410


def test_a_waiting_passage_is_moved_to_next_in_line_by_paragraphs_or_whole(service, book_docx):
    base, queue, out, p = _queued_behind_another(service, book_docx)
    body = {"scan_id": out["scan_id"], "passage_id": p["id"]}
    read = f"{base}/passage-rewrites?scan_id={out['scan_id']}&passage_id={p['id']}"
    call(base + "/prioritise-passage", body)
    assert call(read)[1]["busy"]["move"] == {"left": None}
    status, moved = call(base + "/next-in-line", body)
    assert status == 200 and moved["moved"] == len(p["paragraphs"])
    assert call(read)[1]["busy"]["move"] is None and queue.get("other")["ahead"] == len(p["paragraphs"])
    call(base + "/rewrite-passage", body)
    assert call(read)[1]["whole"]["move"] == {"left": None}  # behind the paragraphs just moved up
    assert call(base + "/next-in-line", {**body, "whole": True}) == (200, {"moved": 1})
    assert call(read)[1]["whole"]["move"] is None


def test_a_replace_check_returns_the_text_and_logs_nothing_until_word_has_made_the_change(service, book_docx):
    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    ledger = ledger_path("C:/books/draft.docx", home)
    before = ledger.read_text(encoding="utf-8")
    body = {"scan_id": out["scan_id"], "passage_id": p["id"], "hash": para["hash"], "current_text": para["text"],
            "rewrite_index": 0}
    status, checked = call(base + "/replace", {**body, "check": True})
    assert status == 200 and checked["text"] and ledger.read_text(encoding="utf-8") == before
    status, done = call(base + "/replace", body)
    assert status == 200 and done["text"] == checked["text"] and ledger.read_text(encoding="utf-8") != before


def test_offers_asked_for_while_they_are_being_worked_out_are_not_worked_out_again(service, book_docx, monkeypatch):
    import threading
    import time

    from provenance.addin import api as api_module

    base, out, p, para, home = _with_a_qualifying_rewrite(service, book_docx)
    api = service[1]
    stored = api.engine.scans[out["scan_id"]]
    calls = []

    def slow_combine(*args):
        calls.append(1)
        time.sleep(0.3)
        return None

    monkeypatch.setattr(api_module, "combine", slow_combine)
    api.combos.clear()
    asks = [threading.Thread(target=api._offers, args=(stored, stored["passages"][p["id"]], frozenset())) for _ in range(4)]
    for t in asks:
        t.start()
    for t in asks:
        t.join()
    assert len(calls) == 1
