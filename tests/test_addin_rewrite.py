"""Rewrites in the author's style: offered only when they lower the passage's score."""

from provenance.addin.rewrite import RewriteQueue, pick_excerpts, qualify, rewrite_prompt
from provenance.aigen import OllamaError
from provenance.corpus import Sample


class FakeEngine:
    """Scores a passage by its length: fewer words, lower score."""

    def passage_score(self, texts):
        return min(0.99, sum(len(t.split()) for t in texts) / 20)


def _passage(group, h, text="one two three four five six seven eight", window=1, others=("nine ten",)):
    texts = [text, *others]
    return {"id": f"P-{window:03d}", "window": window, "group": group, "score": 0.9, "texts": texts,
            "paragraphs": [{"hash": h, "text": text, "pos": 0, "word_index": window}]}


def test_only_rewrites_that_lower_the_passage_score_qualify():
    texts = ["aaa bbb ccc ddd eee fff", "ggg hhh"]  # 8 words -> 0.40
    q = qualify(FakeEngine(), texts, 0, "short", original=0.40, cutoff=0.30)
    assert q == {"text": "short", "score": 0.15, "clears": True}
    assert qualify(FakeEngine(), texts, 0, "now it is a good deal longer than before", 0.40, 0.30) is None
    lowered = qualify(FakeEngine(), texts, 0, "a b c d e", original=0.40, cutoff=0.30)
    assert lowered["clears"] is False and lowered["score"] == 0.35


def test_excerpts_are_pre_2022_and_never_from_the_open_document():
    s = lambda year, text, stratum="A": Sample(stratum, "x", year, text, len(text.split()))
    samples = [s(2019, "An old note about the barn roof."), s(2023, "A new note."), s(2018, "Text in the manuscript too."),
               s(None, "An undated long document.", "D")]
    ex = pick_excerpts(samples, exclude_text="... Text in the manuscript too. ...", n=5)
    assert ex == ["An old note about the barn roof."]
    assert "An undated long document." in pick_excerpts(samples, "", n=5, include_undated=True)


def test_excerpts_are_cut_to_about_150_words():
    long = " ".join(["word"] * 400) + "."
    assert len(pick_excerpts([Sample("A", "x", 2015, long, 401)], "", n=1)[0].split()) <= 150


def test_prompt_carries_excerpts_and_the_paragraph():
    p = rewrite_prompt("The paragraph.", ["Excerpt one."])
    assert "Excerpt one." in p and "The paragraph." in p and "do not copy" in p
    assert "Excerpt" not in rewrite_prompt("The paragraph.", [])


def _queue(tmp_path, reply=lambda prompt: "short one", name="gemma4:latest"):
    seen = []

    def factory(temperature):
        def complete(prompt):
            seen.append((temperature, prompt.rsplit("PASSAGE:", 1)[-1].strip()))
            return reply(prompt)
        return complete

    return RewriteQueue(FakeEngine(), factory, [], tmp_path, name), seen


def test_rewriter_down_still_gives_self_edit(tmp_path):
    def down(prompt):
        raise OllamaError("cannot reach Ollama at http://localhost:11434: refused")
    q, _ = _queue(tmp_path, down)
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q.run_pending()
    r = q.get("h1")
    assert r["state"] == "unavailable" and "isn't running" in r["reason"]


def test_missing_model_is_named(tmp_path):
    def missing(prompt):
        raise OllamaError('Ollama refused the request (404): {"error":"model \\"gemma4:latest\\" not found"}')
    q, _ = _queue(tmp_path, missing)
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q.run_pending()
    assert "gemma4:latest isn't installed on this PC" in q.get("h1")["reason"]


def test_plain_reasons_carry_no_commands():
    from provenance.addin.rewrite import _plain_reason
    for msg in ["cannot reach Ollama at x", "model not found (404)"]:
        text = _plain_reason(RuntimeError(msg), "gemma4:latest")
        assert "ollama pull" not in text and "run:" not in text
    assert _plain_reason(RuntimeError("model not found (404)"), "gemma4:latest") ==         "The model gemma4:latest isn't installed on this PC: choose another in Settings."
    assert _plain_reason(RuntimeError("cannot reach Ollama"), "x") ==         "The program that writes rewrites on this PC isn't running: start it, then press Try again."


def test_two_candidates_ready_and_sorted(tmp_path):
    replies = iter(["a b c", "a b"])
    q, seen = _queue(tmp_path, lambda p: next(replies))
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q.run_pending()
    r = q.get("h1")
    assert r["state"] == "ready" and [x["text"] for x in r["rewrites"]] == ["a b", "a b c"]
    assert sorted(t for t, _ in seen) == [0.7, 1.0]


def test_strong_before_mild_weak_waits_and_prioritise_jumps_the_queue(tmp_path):
    q, seen = _queue(tmp_path)
    q.enqueue([_passage("mild", "m", "mild text here", 1), _passage("strong", "s", "strong text here", 2),
               _passage("weak", "w", "weak text here", 3)], cutoff=0.3)
    assert q.get("w")["state"] == "on_request"
    q.prioritise("w")
    q.run_pending()
    order = [text for _, text in seen][::2]
    assert order == ["weak text here", "strong text here", "mild text here"]


def test_cache_survives_a_new_queue(tmp_path):
    q, seen = _queue(tmp_path)
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q.run_pending()
    q2, seen2 = _queue(tmp_path, lambda p: (_ for _ in ()).throw(AssertionError("should not be asked")))
    q2.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q2.run_pending()
    assert q2.get("h1")["state"] == "ready" and not seen2


def test_prompt_asks_for_about_the_same_length():
    assert "about the same length as the passage (4 words)" in rewrite_prompt("One two three four.", [])


def test_the_queue_times_each_paragraph_and_remembers_the_average(tmp_path):
    clock = [100.0]
    mid = []

    def reply(prompt):
        clock[0] += 20  # each draft takes 20 s; two drafts per paragraph
        mid.append(q.timing()["running_for"])
        return "short one"

    q, _ = _queue(tmp_path, reply)
    q.clock = lambda: clock[0]
    assert q.timing() == {"elapsed": None, "seconds_per_paragraph": None, "running_for": None}
    q.enqueue([_passage("strong", "h1"), _passage("mild", "h2", window=2)], cutoff=0.3)
    q.run_pending()
    assert mid == [20, 40, 20, 40]  # how long the paragraph in hand has been running
    assert q.timing() == {"elapsed": 80, "seconds_per_paragraph": 40, "running_for": None}

    q2, _ = _queue(tmp_path, reply)  # a new session starts from the average it learned
    q2.clock = lambda: clock[0]
    assert q2.timing()["seconds_per_paragraph"] == 40
    q2.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q2.run_pending()  # from the cache: instant, so it must not drag the average down
    assert q2.timing()["seconds_per_paragraph"] == 40


def test_a_paragraph_says_how_long_it_has_run_and_about_how_long_is_left(tmp_path):
    (tmp_path / "timing.json").write_text('{"gemma4:latest": 100}', encoding="utf-8")  # 100 s a paragraph, learned before
    clock = [0.0]
    q, _ = _queue(tmp_path)
    q.clock = lambda: clock[0]
    q.enqueue([_passage("strong", "a"), _passage("strong", "b", window=2), _passage("strong", "c", window=3)], cutoff=0.3)
    assert q.get("a")["left"] == 100 and q.get("c")["left"] == 300  # nothing in hand: the ones ahead, then its own
    q._take()  # "a" starts
    clock[0] = 30
    a, b, c = q.get("a"), q.get("b"), q.get("c")
    assert (a["running_for"], a["left"], a["seconds_per_paragraph"]) == (30, 70, 100)
    assert (b["running_for"], b["left"]) == (None, 170)  # the rest of "a", then its own
    assert c["left"] == 270
    clock[0] = 130  # "a" runs past the usual time: never a negative wait
    assert q.get("a")["left"] == 0 and q.get("b")["left"] == 100


def test_with_no_paragraph_timed_yet_no_time_left_is_guessed(tmp_path):
    clock = [0.0]
    q, _ = _queue(tmp_path)
    q.clock = lambda: clock[0]
    q.enqueue([_passage("strong", "a")], cutoff=0.3)
    q._take()
    clock[0] = 12
    s = q.get("a")
    assert (s["running_for"], s["left"], s["seconds_per_paragraph"]) == (12, None, None)
    assert q.get("nope")["left"] is None


def test_paragraphs_that_do_not_drive_the_flag_wait_to_be_asked_for(tmp_path):
    q, _ = _queue(tmp_path)
    p = _passage("strong", "h1")
    p["paragraphs"].append({"hash": "h2", "text": "nine ten", "pos": 1, "word_index": 2, "key": False})
    p["paragraphs"][0]["key"] = True
    q.enqueue([p], cutoff=0.3)
    assert q.get("h1")["state"] == "pending" and q.get("h2")["state"] == "on_request"
    assert q.counts() == {"ready": 0, "total": 1}


class PlateauEngine:
    """Like the real calibration at the top: the probability is flat at 0.95 while the raw score still moves."""

    def passage_both(self, texts):
        raw = 2.0 + sum(len(t.split()) for t in texts) / 4  # fewer words, lower raw score
        return (0.95 if raw > 2.7 else 0.5), raw

    def passage_score(self, texts):
        return self.passage_both(texts)[0]

    def logit_at(self, p):
        return 2.7


def test_a_rewrite_counts_when_it_lowers_the_raw_score_even_if_the_shown_score_is_flat():
    texts = ["aaa bbb ccc ddd eee fff", "ggg hhh"]  # raw 4.0
    q = qualify(PlateauEngine(), texts, 0, "aaa bbb ccc ddd", original=0.95, cutoff=0.64, original_raw=4.0, cutoff_raw=2.7)
    assert q == {"text": "aaa bbb ccc ddd", "score": 0.95, "clears": False, "toward": 0.38}  # 4.0 -> 3.5 of 4.0 -> 2.7
    assert qualify(PlateauEngine(), texts, 0, "aaa bbb ccc ddd eee fff ggg", 0.95, 0.64, original_raw=4.0, cutoff_raw=2.7) is None
    cleared = qualify(PlateauEngine(), ["aaa bbb ccc ddd eee fff", "ggg"], 0, "a", 0.95, 0.64, original_raw=3.75, cutoff_raw=2.7)
    assert cleared["clears"] is True and cleared["toward"] == 1.0


def test_the_queue_judges_rewrites_on_the_raw_score(tmp_path):
    q = RewriteQueue(PlateauEngine(), lambda t: (lambda prompt: "one two"), [], tmp_path, "m")
    q.enqueue([_passage("strong", "h1")], cutoff=0.64)
    q.run_pending()
    r = q.get("h1")
    assert r["state"] == "ready" and r["rewrites"] and r["rewrites"][0]["toward"] > 0


# ---------------------------------------------------------------- rewrites must keep facts and add no stock phrasing


from provenance.addin.rewrite import lost_facts, vet


def test_lost_facts_are_the_numbers_and_names_a_rewrite_drops():
    original = "In 2012 the storm hit New York, and 1,200 patients moved. The plan worked."
    assert lost_facts(original, "The storm hit New York in 2012 and 1200 patients moved.") == []
    assert lost_facts(original, "The storm hit in 2012 and 1,200 patients moved.") == ["New York"]
    assert lost_facts(original, "In 2013 the storm hit New York, and 1,200 patients moved.") == ["2012"]
    assert lost_facts("The plan worked. Then it failed.", "It failed after working.") == []  # sentence openers are not names


def test_vet_refuses_a_rewrite_that_adds_a_stock_phrase_or_drops_a_fact():
    finder = lambda t: [{"phrase": "moreover"}] * t.lower().count("moreover")
    assert vet("Costs rose in 2019.", "Costs went up in 2019.", finder) is None
    assert "2019" in vet("Costs rose in 2019.", "Costs went up.", finder)
    assert "moreover" in vet("Costs rose in 2019.", "Moreover, costs rose in 2019.", finder)
    assert vet("Moreover, costs rose in 2019.", "Moreover, costs went up in 2019.", finder) is None  # kept, not added
    assert vet("Costs rose in 2019.", "Costs went up.", None) is not None  # facts are checked before phrases are ready


def test_queue_drops_rewrites_that_fail_the_vet_and_says_why(tmp_path):
    q, _ = _queue(tmp_path, reply=lambda prompt: "short one")
    q.enqueue([_passage("strong", "h1", text="In 2012 we had eight people on four teams")], cutoff=0.3)
    q.run_pending()
    r = q.get("h1")
    assert r["rewrites"] == [] and "2012" in r["reason"]
    assert r["refused"] == ["dropped 2012"]  # the panel words it
    q2, _ = _queue(tmp_path / "b", reply=lambda prompt: "moreover short")
    q2.phrase_finder = lambda t: [{"phrase": "moreover"}] * t.count("moreover")
    q2.enqueue([_passage("strong", "h2")], cutoff=0.3)
    q2.run_pending()
    assert q2.get("h2")["rewrites"] == [] and "moreover" in q2.get("h2")["reason"]


# ---------------------------------------------------------------- a rewriter that sends text away writes only what is asked for


def test_an_on_request_rewriter_writes_only_the_paragraphs_asked_for(tmp_path):
    q, seen = _queue(tmp_path)
    q.enqueue([_passage("strong", "h1"), _passage("strong", "h2", window=2)], cutoff=0.3)
    q.prioritise("h1")  # opened under the local rewriter: not a request to send it anywhere
    q.set_rewriter(q.factory, "claude-x", on_request_only=True)
    assert q.get("h1")["state"] == q.get("h2")["state"] == "on_request"
    q.enqueue([_passage("mild", "h3", window=3)], cutoff=0.3)
    q.run_pending()
    assert seen == [] and q.get("h3")["state"] == "on_request"
    assert q.counts() == {"ready": 0, "total": 0}  # nothing is waiting until the author asks
    q.prioritise("h2")
    q.run_pending()
    assert {p for _, p in seen} == {"one two three four five six seven eight"} and q.get("h2")["state"] == "ready"
    assert q.get("h1")["state"] == "on_request" and q.counts() == {"ready": 1, "total": 1}


def test_back_on_this_pc_the_waiting_paragraphs_start_again(tmp_path):
    q, _ = _queue(tmp_path)
    q.enqueue([_passage("strong", "h1"), _passage("weak", "h2", window=2)], cutoff=0.3)
    q.set_rewriter(q.factory, "claude-x", on_request_only=True)
    q.set_rewriter(q.factory, "gemma4:latest")
    assert q.get("h1")["state"] == "pending" and q.get("h2")["state"] == "on_request"  # Weak still waits to be asked


def test_a_paragraph_already_being_written_finishes_with_the_rewriter_it_started_with(tmp_path):
    calls = []
    local = lambda t: (lambda prompt: calls.append("local") or "short one")
    q = RewriteQueue(FakeEngine(), local, [], tmp_path, "gemma4:latest")
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    job = q._take()
    q.set_rewriter(lambda t: (lambda prompt: calls.append("claude") or "short one"), "claude-x", on_request_only=True)
    q._do(job)
    assert calls == ["local", "local"]


# ---------------------------------------------------------------- a passage scanned again


def test_a_ready_job_with_rewrites_keeps_what_they_were_graded_against(tmp_path):
    q, _ = _queue(tmp_path)
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q.run_pending()
    old = list(q.jobs["h1"]["texts"])
    again = _passage("strong", "h1", others=("an edited neighbour",))
    q.enqueue([again], cutoff=0.3)
    assert q.jobs["h1"]["texts"] == old and q.get("h1")["state"] == "ready"  # the service sees the change and regrades


def test_a_cleared_passage_writes_nothing_until_asked(tmp_path):
    q, seen = _queue(tmp_path)
    q.enqueue([_passage("cleared", "h1")], cutoff=0.3)
    q.run_pending()
    assert seen == [] and q.get("h1")["state"] == "on_request"
    q.prioritise("h1")
    q.run_pending()
    assert q.get("h1")["state"] == "ready"


# ---------------------------------------------------------------- the drafts kept for combining


def test_a_paragraph_keeps_its_vetted_drafts_even_when_none_qualifies_alone(tmp_path):
    longer = "a long reply that does not lower anything at all here " + "and goes on " * 4  # past the 0.9 the passage has
    longer = longer.strip()
    q, _ = _queue(tmp_path, reply=lambda prompt: longer)
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    assert q.drafts("h1") == []  # nothing written yet
    q.run_pending()
    assert q.get("h1")["rewrites"] == [] and q.drafts("h1") == [longer]  # both temperatures gave the same text
    q.drafts("h1").append("x")
    assert q.drafts("h1") == [longer] and q.drafts("nope") == []
    refuses, _ = _queue(tmp_path / "b")
    refuses.vet = lambda *a: "dropped everything"
    refuses.enqueue([_passage("strong", "h2")], cutoff=0.3)
    refuses.run_pending()
    assert refuses.drafts("h2") == []


# ---------------------------------------------------------------- combining a passage's drafts


from provenance.addin.rewrite import combine, target_for


class Words:
    """A passage's score is its word count over ``per``."""

    def __init__(self, per=20):
        self.per = per

    def passage_score(self, texts):
        return min(0.99, sum(len(t.split()) for t in texts) / self.per)


def _w(n, tag="w"):
    return " ".join(f"{tag}{i}" for i in range(n))


def _options(*drafts):
    return [(pos, f"h{pos}", list(d)) for pos, d in enumerate(drafts)]


def test_the_target_is_the_line_for_a_flagged_passage_and_clear_for_one_under_it():
    assert target_for(0.9, 0.6) == ("line", 0.6) and target_for(0.6, 0.6) == ("clear", 0.3)


def test_combine_offers_the_smallest_set_that_gets_a_flagged_passage_under_the_line():
    texts = [_w(8), _w(7), _w(4)]  # 19 words, 0.95; the line (0.5) is 10 words
    offer = combine(Words(), texts, _options([_w(3, "b")], [_w(2, "c"), _w(5, "d")], [_w(3, "e")]), cutoff=0.5)
    assert [(p["pos"], p["hash"], p["text"]) for p in offer["paragraphs"]] == [(0, "h0", _w(3, "b")), (1, "h1", _w(2, "c"))]
    assert offer["reaches"] == "line" and offer["target"] == "line" and offer["score"] == 0.45 and offer["toward"] == 1.0


def test_combine_aims_a_weak_passage_at_clear_not_the_line():
    texts = [_w(6), _w(5)]  # 0.55, already under the line (0.6); Clear is below 0.3
    offer = combine(Words(), texts, _options([_w(3, "a")], [_w(1, "b")]), cutoff=0.6)
    assert offer["target"] == "clear" and offer["reaches"] == "clear" and [p["pos"] for p in offer["paragraphs"]] == [0, 1]
    # exactly half the line is still Weak, not Clear
    at_half = combine(Words(), texts, _options([_w(1, "a")], []), cutoff=0.6)
    assert at_half["score"] == 0.3 and at_half["reaches"] is None


def test_combine_leaves_out_drafts_that_do_not_help():
    texts = [_w(10), _w(5), _w(4)]
    offer = combine(Words(), texts, _options([_w(2, "a")], [_w(9, "b")], []), cutoff=0.6)
    assert [p["pos"] for p in offer["paragraphs"]] == [0]


def test_combine_offers_nothing_below_the_minimum_gain():
    texts = [_w(30), _w(12)]  # 0.42 on a 100-word scale: a word is 0.01
    assert combine(Words(100), texts, _options([_w(28, "a")], [_w(10, "b")]), cutoff=0.1) is None
    # crossing the line does not excuse a set from the minimum gain
    assert combine(Words(100), texts, _options([_w(27, "a")], []), cutoff=0.4) is None
    both = combine(Words(100), texts, _options([_w(27, "a")], [_w(9, "b")]), cutoff=0.4)
    assert both["reaches"] == "line" and len(both["paragraphs"]) == 2


def test_combine_offers_the_full_helpful_set_when_nothing_reaches_the_target():
    texts = [_w(9), _w(8), _w(2)]
    offer = combine(Words(), texts, _options([_w(7, "a")], [_w(6, "b")], [_w(5, "c")]), cutoff=0.2)
    assert offer["reaches"] is None and [p["pos"] for p in offer["paragraphs"]] == [0, 1]
    assert 0 < offer["toward"] < 1


# ---------------------------------------------------------------- drafts already on disk


def test_drafts_already_on_disk_are_shown_without_writing_even_for_paragraphs_that_wait_to_be_asked(tmp_path):
    q, _ = _queue(tmp_path)
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q.run_pending()
    for on_request in (False, True):
        q2, seen = _queue(tmp_path, lambda p: (_ for _ in ()).throw(AssertionError("should not be asked")))
        q2.on_request_only = on_request
        q2.enqueue([_passage("weak", "h1"), _passage("weak", "h9", window=2)], cutoff=0.3)
        q2.run_pending()
        assert q2.get("h1")["state"] == "ready" and q2.get("h9")["state"] == "on_request" and not seen


def test_a_job_waiting_on_the_disk_never_writes_if_the_drafts_are_gone(tmp_path):
    q, _ = _queue(tmp_path)
    q.enqueue([_passage("strong", "h1")], cutoff=0.3)
    q.run_pending()
    q2, seen = _queue(tmp_path)
    q2.on_request_only = True
    q2.enqueue([_passage("strong", "h1")], cutoff=0.3)
    for f in tmp_path.glob("h1-*.json"):
        f.unlink()
    q2.run_pending()
    assert seen == [] and q2.get("h1")["state"] == "on_request"


def test_prioritise_many_queues_in_the_order_given_ahead_of_the_rest(tmp_path):
    q, seen = _queue(tmp_path)
    q.enqueue([_passage("strong", "s", "strong text here", 1), _passage("weak", "w1", "weak one", 2),
               _passage("weak", "w2", "weak two", 3)], cutoff=0.3)
    assert q.prioritise_many(["w1", "w2", "nope"]) == 2
    done = []
    q.on_ready = done.append
    q.run_pending()
    assert [text for _, text in seen][::2] == ["weak one", "weak two", "strong text here"] and done == ["w1", "w2", "s"]
    assert q.prioritise_many(["w1"]) == 0  # already written


# ---------------------------------------------------------------- rewriting a whole passage in one go


from provenance.addin.rewrite import split_paragraphs, whole_prompt

TWO = ["The first paragraph mentions 1997 and goes on for a while.", "The second one is here too."]


def _paras(texts=TWO):
    return [{"hash": f"h{i}", "pos": i, "text": t} for i, t in enumerate(texts)]


def test_whole_prompt_asks_for_the_same_number_of_paragraphs():
    p = whole_prompt(TWO, ["Excerpt one."])
    assert "Return exactly 2 paragraphs, separated by blank lines" in p and "Excerpt one." in p and "do not copy" in p
    assert p.endswith("PASSAGE:\n" + "\n\n".join(TWO))


def test_split_paragraphs_refuses_a_different_count():
    assert split_paragraphs("one\n\ntwo\n\nthree", 3) == ["one", "two", "three"]
    assert split_paragraphs("Here is the rewrite:\n\n one \n \n\ntwo\n", 2) == ["one", "two"]
    assert split_paragraphs("one\n\ntwo", 3) is None


def _ask(q, texts=TWO):
    key = q.passage_key([p["hash"] for p in _paras(texts)])
    q.ask_passage(key, _paras(texts), list(texts), 0.9, 0.3)
    return key


def test_a_passage_job_writes_once_and_is_cached(tmp_path):
    q, seen = _queue(tmp_path, reply=lambda prompt: "In 1997, first.\n\nSecond.")
    key = _ask(q)
    assert key.startswith("P-") and q.get(key)["state"] == "pending" and q.get(key)["whole"] is None
    assert q.counts() == {"ready": 0, "total": 2}  # two paragraphs' worth of writing
    q.run_pending()
    got = q.get(key)
    assert got["state"] == "ready" and got["whole"] == ["In 1997, first.", "Second."] and got["reason"] == ""
    assert len(seen) == 1 and list(tmp_path.glob("P-*.json"))
    q2, seen2 = _queue(tmp_path, lambda p: (_ for _ in ()).throw(AssertionError("should not be asked")))
    _ask(q2)
    q2.run_pending()
    assert q2.get(key)["whole"] == ["In 1997, first.", "Second."] and not seen2


def test_a_whole_passage_draft_that_cannot_be_used_says_why_and_can_be_written_again(tmp_path):
    replies = iter(["First without the year.\n\nSecond.", "Only one paragraph, 1997.", "In 1997, first.\n\nSecond."])
    q, _ = _queue(tmp_path, reply=lambda prompt: next(replies))
    key = _ask(q)
    q.run_pending()
    got = q.get(key)
    assert got["whole"] is None and got["reason"] == "No usable rewrite of the passage (paragraph 1 dropped 1997); try again."
    _ask(q)
    q.run_pending()
    assert q.get(key)["reason"] == "The rewrite came back as 1 paragraphs instead of 2, so it can't be placed; try again."
    _ask(q)
    q.run_pending()
    assert q.get(key)["whole"] == ["In 1997, first.", "Second."]


def test_whole_passage_timings_have_their_own_average(tmp_path):
    (tmp_path / "timing.json").write_text('{"gemma4:latest": 100}', encoding="utf-8")
    clock = [0.0]

    def reply(prompt):
        clock[0] += 120
        return "In 1997, first.\n\nSecond."

    q, _ = _queue(tmp_path, reply)
    q.clock = lambda: clock[0]
    assert q.whole_seconds(2) == 200  # none timed yet: the paragraph average times two
    key = _ask(q)
    assert q.get(key)["left"] == 200
    q.run_pending()
    assert q.whole_seconds(2) == 120 and q.timing()["seconds_per_paragraph"] == 100  # the paragraph figure is untouched


def test_the_whole_passage_call_gets_longer_to_answer(tmp_path):
    from provenance.addin.api import ollama_factory

    assert callable(ollama_factory("some-model").long)
    used = []

    def factory(t):
        return lambda prompt: used.append("short") or "In 1997, first.\n\nSecond."

    factory.long = lambda t: (lambda prompt: used.append("long") or "In 1997, first.\n\nSecond.")
    q = RewriteQueue(FakeEngine(), factory, [], tmp_path, "m")
    _ask(q)
    q.run_pending()
    assert used == ["long"]


# ---------------------------------------------------------------- Create rewrites for all


def _run_queue(tmp_path, reply=lambda prompt: "short one"):
    """Three Weak paragraphs and a Strong one registered, with the run's hooks recorded."""
    q, seen = _queue(tmp_path, reply)
    q.enqueue([_passage("weak", "w1", "weak one", 1), _passage("weak", "w2", "weak two", 2),
               _passage("weak", "w3", "weak three", 3)], cutoff=0.3)
    awake, ended = [], []
    q.keep_awake = awake.append
    q.on_run_end = lambda *a: ended.append(a)
    return q, seen, awake, ended


def _asked(seen):
    return [text for _, text in seen][::2]


def test_a_run_queues_every_unwritten_paragraph_behind_author_requests(tmp_path):
    q, seen, awake, ended = _run_queue(tmp_path)
    assert q.run_status()["state"] == "idle"
    assert q.start_run(["w1", "w2", "nope"], "C:/books/draft.docx") == 2
    status = q.run_status()
    assert (status["state"], status["done"], status["total"], status["doc"]) == ("running", 0, 2, "C:/books/draft.docx")
    assert q.get("w3")["state"] == "on_request" and q.counts() == {"ready": 0, "total": 2}
    q.prioritise("w3")  # asked for while the run goes: it goes first
    q.run_pending()
    assert _asked(seen) == ["weak three", "weak one", "weak two"]


def test_a_finished_run_calls_the_end_hook_once_and_single_requests_never_do(tmp_path):
    q, seen, awake, ended = _run_queue(tmp_path)
    q.prioritise("w3")
    q.run_pending()
    assert ended == [] and awake == []
    q.start_run(["w1", "w2", "w3"], "d")
    q.run_pending()
    q.run_pending()
    assert ended == [("done", 2, 2, "d")] and awake == [True, False]
    assert q.run_status()["state"] == "done" and q.counts() == {"ready": 3, "total": 3}


def test_stop_returns_waiting_paragraphs_and_finishes_the_one_in_hand(tmp_path):
    q, seen, awake, ended = _run_queue(tmp_path)
    q.start_run(["w1", "w2", "w3"], "d")
    job = q._take()
    q._wake(job)
    q.stop_run()
    assert [q.get(h)["state"] for h in ("w1", "w2", "w3")] == ["running", "on_request", "on_request"]
    q._do(job)
    q.run_pending()
    assert q.get("w1")["state"] == "ready" and _asked(seen) == ["weak one"]
    assert (q.run_status()["state"], q.run_status()["done"], q.run_status()["total"]) == ("stopped", 1, 3)
    assert ended == [] and awake == [True, False]


def test_a_run_is_never_started_with_a_rewriter_that_sends_text_away(tmp_path):
    q, seen, awake, ended = _run_queue(tmp_path)
    q.set_rewriter(q.factory, "claude-sonnet-5-5", on_request_only=True)
    assert q.start_run(["w1", "w2", "w3"], "d") == 0
    q.run_pending()
    assert seen == [] and q.run_status()["state"] == "idle" and q.get("w1")["state"] == "on_request"


def test_paragraphs_put_back_by_stop_are_no_longer_counted_as_being_written(tmp_path):
    q, _ = _queue(tmp_path)
    q.enqueue([_passage("strong", "s1", "strong one", 1), _passage("strong", "s2", "strong two", 2)], cutoff=0.3)
    q.start_run(["s1", "s2"], "d")
    q.stop_run()
    assert q.get("s2")["state"] == "on_request"
    assert q.counts() == {"ready": 0, "total": 0}  # else the pane would wait for them for good


def test_a_dead_rewriter_pauses_the_run_once_and_lets_the_pc_sleep(tmp_path):
    def down(prompt):
        raise OllamaError("cannot reach Ollama at x")

    q, _, awake, ended = _run_queue(tmp_path, down)
    q.start_run(["w1", "w2", "w3"], "d")
    q.run_pending()
    status = q.run_status()
    assert status["state"] == "paused" and "isn't running" in status["reason"]
    assert ended == [("paused", 0, 3, "d")] and awake == [True, False]
    assert [q.get(h)["state"] for h in ("w1", "w2", "w3")] == ["unavailable", "on_request", "on_request"]


def test_one_paragraph_failing_for_its_own_reason_does_not_pause_the_run(tmp_path):
    def odd(prompt):
        if "weak one" in prompt:
            raise ValueError("that paragraph upsets the model")
        return "short one"

    q, _, awake, ended = _run_queue(tmp_path, odd)
    q.start_run(["w1", "w2"], "d")
    q.run_pending()
    assert ended == [("done", 2, 2, "d")] and q.get("w2")["state"] == "ready"


def test_switching_to_claude_stops_the_run_without_the_end_hook(tmp_path):
    q, seen, awake, ended = _run_queue(tmp_path)
    q.start_run(["w1", "w2"], "d")
    q.set_rewriter(q.factory, "claude-x", on_request_only=True)
    q.run_pending()
    status = q.run_status()
    assert (status["state"], status["reason"]) == ("stopped", "Rewriting switched to Claude, so the run stopped.")
    assert seen == [] and ended == [] and q.get("w1")["state"] == "on_request"


def test_a_rescan_withdraws_waiting_paragraphs_that_are_gone(tmp_path):
    q, seen, awake, ended = _run_queue(tmp_path)
    q.start_run(["w1", "w2", "w3"], "d")
    assert q.withdraw_missing({"w1"}, "another document") == 0
    assert q.withdraw_missing({"w1", "w3"}, "d") == 1
    assert q.get("w2")["state"] == "on_request" and q.run_status()["total"] == 2
    q.run_pending()
    assert ended == [("done", 2, 2, "d")]


def test_a_run_says_about_how_long_is_left(tmp_path):
    (tmp_path / "timing.json").write_text('{"gemma4:latest": 100}', encoding="utf-8")
    clock = [0.0]
    q, seen, awake, ended = _run_queue(tmp_path)
    q.clock = lambda: clock[0]
    q.start_run(["w1", "w2", "w3"], "d")
    assert q.run_status()["left"] == 300
    q._take()
    clock[0] = 40
    assert (q.run_status()["left"], q.run_status()["elapsed"]) == (260, 40)


def test_prompts_name_the_words_a_page_needs_kept():
    from provenance.addin.rewrite import rewrite_prompt, whole_prompt

    assert "Keep these words" not in rewrite_prompt("One two.", []) + whole_prompt(["One.", "Two."], [])
    line = 'Keep these words exactly as they are, once each: "price list"; "never".'
    assert line in rewrite_prompt("One two.", [], ["price list", "never"])
    assert line in whole_prompt(["One.", "Two."], [], ["price list", "never"])
    with_keep = rewrite_prompt("One two.", ["an excerpt"], ["price list"])
    assert with_keep.replace('Keep these words exactly as they are, once each: "price list".\n\n', "") == rewrite_prompt("One two.", ["an excerpt"])


def test_a_paragraph_can_be_moved_to_next_in_line(tmp_path):
    (tmp_path / "timing.json").write_text('{"gemma4:latest": 100}', encoding="utf-8")
    clock = [0.0]
    q, _ = _queue(tmp_path)
    q.clock = lambda: clock[0]
    q.enqueue([_passage("strong", "a", "text a", 1), _passage("strong", "b", "text b", 2),
               _passage("strong", "c", "text c", 3), _passage("weak", "d", "text d", 4)], cutoff=0.3)
    q.prioritise_many(["a", "b", "c", "d"])  # all asked for, so opening one cannot get it past the others
    q._take()  # "a" starts
    clock[0] = 40
    assert q.get("d")["ahead"] == 2 and q.get("d")["move"] == {"left": 160}  # the rest of "a", then its own
    assert q.get("b")["move"] is None and q.get("a")["move"] is None  # already next; already being written
    assert q.move_offer(["c", "d"]) == {"left": 260}  # both, one after the other
    assert q.move_to_next(["d", "a", "nope"]) == 1  # only what is still waiting
    d = q.get("d")
    assert (d["ahead"], d["left"], d["move"]) == (0, 160, None) and q.get("b")["ahead"] == 1
    assert q.move_to_next(["b"]) == 1  # the latest one asked for goes first
    done = []
    q.on_ready = done.append
    q.run_pending()
    assert done == ["b", "d", "c"]


def test_a_moved_paragraph_loses_its_place_when_the_queue_drops_it(tmp_path):
    q, _ = _queue(tmp_path)
    q.enqueue([_passage("strong", "b", "text b", 2), _passage("strong", "c", "text c", 3)], cutoff=0.3)
    assert q.get("c")["move"] == {"left": None}  # nothing timed yet: offered, with no guess
    q.move_to_next(["c"])
    q.set_rewriter(q.factory, "claude", on_request_only=True)  # nothing waiting is sent
    q.prioritise("c")
    q.prioritise("b")  # both asked again: page order, the old jump forgotten
    assert q.get("b")["ahead"] == 0 and q.get("c")["ahead"] == 1
