"""The two things the service asks of Windows during Create rewrites for all: stay awake, and tell the author."""

import pytest

from provenance.addin.notify import keep_awake, notify, run_end_message


def test_keep_awake_asks_windows_not_to_sleep_and_lets_go():
    flags = []
    keep_awake(True, call=flags.append)
    keep_awake(False, call=flags.append)
    assert flags == [0x80000001, 0x80000000]


def test_keep_awake_never_raises():
    def broken(flags):
        raise OSError("no such call")

    keep_awake(True, call=broken)


def test_the_notification_text_is_passed_as_data_never_as_part_of_the_command():
    seen = {}

    class Done:
        returncode = 0

    def run(args, **kw):
        seen.update(args=args, **kw)
        return Done()

    assert notify("Provenance", "Ready for $(evil) 'draft'.docx", run=run) is True
    command = " ".join(seen["args"])
    assert seen["args"][0] == "powershell" and "-NoProfile" in seen["args"] and "evil" not in command
    assert seen["env"]["PROVENANCE_TOAST_TITLE"] == "Provenance"
    assert seen["env"]["PROVENANCE_TOAST_TEXT"] == "Ready for $(evil) 'draft'.docx"
    assert seen["timeout"] > 0


def test_a_notification_that_cannot_be_shown_is_only_reported():
    def run(args, **kw):
        raise OSError("powershell is not there")

    assert notify("a", "b", run=run) is False

    class Failed:
        returncode = 1

    assert notify("a", "b", run=lambda args, **kw: Failed()) is False


def test_the_end_of_a_run_names_the_document_and_the_count():
    assert run_end_message("done", 212, 212, "C:\\books\\My draft.docx", "") == (
        "Provenance", "Rewrites are ready for My draft.docx (212 paragraphs). Reopen it and press Scan.")
    assert run_end_message("done", 1, 1, "file:///C:/books/My%20draft.docx", "")[1].startswith(
        "Rewrites are ready for My draft.docx (1 paragraph).")
    assert run_end_message("done", 2, 2, "https://example.com/docs/a%20b.docx?web=1", "")[1].startswith(
        "Rewrites are ready for a b.docx")
    assert run_end_message("done", 2, 2, "", "")[1].startswith("Rewrites are ready for your document")
    reason = "The program that writes rewrites on this PC isn't running: start it, then press Try again."
    assert run_end_message("paused", 37, 212, "d.docx", reason) == (
        "Provenance", f"Rewriting stopped after 37 of 212 paragraphs: {reason}")


@pytest.mark.parametrize("name", ["about.md", "about.markdown", "services.yaml", "services.YML"])
def test_the_end_of_a_run_on_a_page_says_how_to_open_it_again(name):
    assert run_end_message("done", 3, 3, f"C:\\site\\{name}", "")[1] == (
        f"Rewrites are ready for {name} (3 paragraphs). Open it again with Provenance check and press Scan.")
