import mailbox
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timezone

from typer.testing import CliRunner

from provenance.cli import app
from provenance.dedupe import NearDuplicateIndex
from provenance.mail import clean_body, load_mail


def eng(n: int, tag: str) -> str:
    """About n English words with a unique tag, rich in common words so it reads as English."""
    sentence = "We need to review the {t}{i} plan and then send the notes to the team before the meeting because it will help us."
    out, i = [], 0
    while len(" ".join(out).split()) < n:
        out.append(sentence.format(t=tag, i=i))
        i += 1
    return " ".join(out)


def message(body, when, to="pat@example.com", labels="Sent", subject="Plan", html=None, extra=None):
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = "matt@example.com", to, subject
    m["Date"] = format_datetime(datetime(*when, 12, 0, tzinfo=timezone.utc))
    if labels is not None:
        m["X-Gmail-Labels"] = labels
    for k, v in (extra or {}).items():
        m[k] = v
    if html is not None:
        m.set_content("fallback")
        m.clear_content()
        m.set_content(html, subtype="html")
    else:
        m.set_content(body)
    return m


def write_mbox(tmp_path, messages):
    path = tmp_path / "sent.mbox"
    box = mailbox.mbox(str(path))
    for m in messages:
        box.add(m)
    box.flush()
    return path


def test_clean_body_keeps_only_what_you_wrote():
    raw = (
        "Pat,\n\nHere is my own text about the plan. See https://example.com/x or mail me at matt@example.com.\n\n"
        "> quoted line from earlier\n\nBest regards,\nMatt Hartzman\nCIO | Example LLC\n630-555-0100\n\n"
        "On Tue, Jan 4, 2019 at 3:00 PM Pat <pat@example.com> wrote:\nOld text that must go.\n"
    )
    out = clean_body(raw)
    assert "own text about the plan" in out
    for gone in ("example.com", "quoted line", "Best regards", "Old text", "630-555"):
        assert gone not in out


def test_clean_body_cuts_outlook_headers_disclaimers_and_forwards():
    assert "Original" not in clean_body("My words.\n\n-----Original Message-----\nOriginal body")
    assert "Subject" not in clean_body("My words.\n\nFrom: Pat\nSent: Monday\nSubject: Re: x\nOld")
    assert "intended" not in clean_body("My words.\n\nThis email is confidential and intended only for the recipient.")
    assert "iPhone" not in clean_body("My words.\n\nSent from my iPhone")


def test_load_mail_keeps_sent_english_prose_and_reports_the_rest(tmp_path):
    boundary_signature = "\n\nBest,\nMatt\nVP, Example\n\nOn Mon, Jan 3, 2019 at 1:00 PM Pat wrote:\n> old"
    msgs = [
        message(eng(130, "keep") + boundary_signature, (2019, 3, 1)),  # kept (A)
        message(eng(130, "keep") + boundary_signature, (2019, 3, 2)),  # near-duplicate of the first
        message(eng(40, "short"), (2019, 3, 3)),  # too short
        message(eng(130, "inbox"), (2019, 3, 4), labels="Inbox"),  # not sent by you
        message(eng(130, "late"), (2023, 3, 4)),  # outside A's date range
        message("Hola, necesitamos revisar el plan antes de la reunion. " * 20, (2019, 3, 5)),  # not English
        message(eng(130, "auto"), (2019, 3, 6), subject="Automatic reply: away"),  # automatic reply
        message(None, (2019, 3, 7), html="<p>" + eng(130, "html") + "</p><blockquote>" + eng(130, "quoted") + "</blockquote>"),
        message(eng(130, "nolabel"), (2019, 3, 8), labels=None),  # cannot tell
    ]
    c = load_mail(write_mbox(tmp_path, msgs), stratum="A", date_limit="2022-01-01")
    text = "\n".join(s.text for s in c.samples)
    assert "keep0" in text and "html0" in text and "quoted0" not in text  # html read, quoted block dropped
    assert c.messages_kept == 2 and all(s.stratum == "A" and s.year == 2019 for s in c.samples)
    assert c.skipped["near-duplicate"] == 1
    assert c.skipped["not sent by you"] == 1 and c.skipped["outside the date range"] == 1
    assert c.skipped["not English"] == 1 and c.skipped["automatic reply or bounce"] == 1
    assert c.skipped["under 100 words of your own text"] == 1
    assert sum(1 for k in c.skipped if k.startswith("cannot tell")) == 1
    assert "Best" not in text and "old" not in text.split()


def test_stratum_b_range_and_address_fallback(tmp_path):
    msgs = [
        message(eng(130, "b1"), (2023, 5, 1), labels=None),
        message(eng(130, "b1b"), (2023, 6, 1), labels=None),
        message(eng(130, "a1"), (2019, 5, 1), labels=None),
        message(eng(130, "b2"), (2025, 2, 1), labels=None),
    ]
    path = write_mbox(tmp_path, msgs)
    c = load_mail(path, "B", "2022-01-01", "2025-01-01", my_addresses=["MATT@example.com"])
    assert c.messages_kept == 2 and c.samples[0].year == 2023 and c.samples[0].stratum == "B"
    assert c.skipped["outside the date range"] == 2


def test_no_recipient_supplies_more_than_ten_percent(tmp_path):
    msgs = [message(eng(120, f"x{i}"), (2019, 1, 1 + i), to=f"p{i}@example.com") for i in range(10)]
    msgs += [message(eng(120, f"y{i}"), (2019, 2, 1 + i), to="chatty@example.com") for i in range(10)]
    c = load_mail(write_mbox(tmp_path, msgs), "A", date_limit="2022-01-01")
    assert c.skipped["over the 10% share per recipient"] >= 8
    assert c.messages_kept <= 12


def test_near_duplicate_index():
    idx = NearDuplicateIndex()
    base = eng(200, "doc")
    assert not idx.seen(base)
    assert idx.seen(base + " one extra closing sentence here.")
    assert not idx.seen(eng(200, "different"))


def test_cli_import_mail(tmp_path):
    path = write_mbox(tmp_path, [message(eng(130, "c1"), (2019, 3, 1)), message(eng(130, "c2"), (2019, 3, 2))])
    res = CliRunner().invoke(app, ["import-mail", str(path)])
    assert res.exit_code == 0, res.output
    assert "1 windows" in res.output and "read in memory only" in res.output.replace("\n", " ")
    assert CliRunner().invoke(app, ["import-mail", str(tmp_path / "none.mbox")]).exit_code == 1


def all_mail(tmp_path):
    """An all-mail style export: your sent mail mixed with mail you received."""
    msgs = [message(eng(130, f"s{i}"), (2019, 1 + i, 5)) for i in range(4)]
    msgs += [message(eng(130, f"in{i}"), (2019, 1 + i, 6), labels="Inbox,Important") for i in range(6)]
    msgs += [message(eng(130, "spam"), (2019, 2, 7), labels="Spam")]
    return write_mbox(tmp_path, msgs)


def test_extract_sent_copies_only_your_mail_and_loads_identically(tmp_path):
    from provenance.mail import extract_sent

    src = all_mail(tmp_path)
    dst = tmp_path / "out" / "Sent.mbox"
    copied, scanned = extract_sent(src, dst)
    assert (copied, scanned) == (4, 11)
    kept = [m["X-Gmail-Labels"] for m in mailbox.mbox(str(dst))]
    assert kept == ["Sent"] * 4
    a = load_mail(src, "A", date_limit="2022-01-01")
    b = load_mail(dst, "A", date_limit="2022-01-01")
    assert [s.text for s in a.samples] == [s.text for s in b.samples]
    assert a.skipped["not sent by you"] == 7 and "not sent by you" not in b.skipped
    import pytest as _pytest

    with _pytest.raises(FileExistsError):
        extract_sent(src, dst)  # never overwrites


def test_cli_extract_sent(tmp_path):
    src = all_mail(tmp_path)
    out = tmp_path / "out" / "Sent.mbox"  # not beside the source: Windows sees sent.mbox and Sent.mbox as one file
    res = CliRunner().invoke(app, ["extract-sent", str(src), "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert "Copied 4 of 11" in " ".join(res.output.split()) and out.exists()
    assert CliRunner().invoke(app, ["extract-sent", str(src), "--out", str(out)]).exit_code == 1  # exists
    assert CliRunner().invoke(app, ["extract-sent", str(tmp_path / "none.mbox")]).exit_code == 1


def test_two_strata_read_the_export_only_once(tmp_path, monkeypatch):
    import mailbox as mb

    msgs = [message(eng(130, "a"), (2019, 3, 1)), message(eng(130, "b"), (2023, 3, 1))]
    path = write_mbox(tmp_path, msgs)
    a = load_mail(path, "A", date_limit="2022-01-01")
    monkeypatch.setattr(mb, "mbox", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("export was read again")))
    b = load_mail(path, "B", "2022-01-01", "2025-01-01")
    assert a.messages_kept == 1 and b.messages_kept == 1


def test_a_later_run_reuses_the_index_and_reads_only_your_messages(tmp_path, monkeypatch):
    import mailbox as mb

    from provenance import mail

    msgs = [message(eng(130, "a"), (2019, 3, 1)), message(eng(130, "b"), (2020, 3, 1), labels="Inbox"),
            message("Auto", (2019, 4, 1), subject="Out of office: away", extra={"Auto-Submitted": "auto-replied"})]
    path = write_mbox(tmp_path, msgs)
    seen = []
    first = load_mail(path, "A", date_limit="2022-01-01", progress=lambda n, k: seen.append((n, k)))
    assert seen and seen[0] == (0, 0)
    files = list(mail.INDEX_DIR.glob("*.json"))
    assert len(files) == 1
    stored = files[0].read_text(encoding="utf-8")
    assert "review the" not in stored and "pat@example.com" not in stored  # positions and counts only

    mail._SCAN_CACHE.clear()  # as in a new run
    monkeypatch.setattr(mb, "mbox", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("export was indexed again")))
    second = load_mail(path, "A", date_limit="2022-01-01", progress=lambda n, k: seen.append("again"))
    assert "again" not in seen
    assert [s.text for s in second.samples] == [s.text for s in first.samples]
    assert second.skipped == first.skipped


def test_a_changed_export_is_indexed_again(tmp_path):
    from provenance import mail

    path = write_mbox(tmp_path, [message(eng(130, "a"), (2019, 3, 1))])
    assert load_mail(path, "A", date_limit="2022-01-01").messages_kept == 1
    box = mailbox.mbox(str(path))
    box.add(message(eng(130, "z"), (2019, 5, 1), to="sam@example.com"))
    box.flush()
    box.close()
    mail._SCAN_CACHE.clear()
    assert load_mail(path, "A", date_limit="2022-01-01").messages_kept == 2


def test_an_unwritable_index_folder_is_not_fatal(tmp_path, monkeypatch):
    from provenance import mail

    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setattr(mail, "INDEX_DIR", blocker / "sub")
    path = write_mbox(tmp_path, [message(eng(130, "a"), (2019, 3, 1))])
    assert load_mail(path, "A", date_limit="2022-01-01").messages_kept == 1
