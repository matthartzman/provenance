from provenance.splitai import guess_register, save_split

DOC = " ".join(["word"] * 130)


def test_split_and_manifest(tmp_path):
    text = f"Subject: hi\n\nHi Sam,\n{DOC}\n====\nChapter One\n{DOC}\n====\nshort\n"
    got = save_split(text, tmp_path, "chat gpt")
    assert got == ["chat-gpt_01.txt", "chat-gpt_02.txt"]
    rows = (tmp_path / "manifest.csv").read_text().splitlines()
    assert rows[0] == "file,model,edit_level,register" and len(rows) == 3
    assert "email" in rows[1]
    more = save_split(text, tmp_path, "chat gpt")
    assert more == ["chat-gpt_03.txt", "chat-gpt_04.txt"]


def test_guess_register():
    assert guess_register("Chapter Four: x") == "a chapter of a business book"


def test_other_separators_and_failure(tmp_path):
    import pytest

    d = " ".join(["word"] * 130)
    assert len(save_split(f"{d}\n---\n{d}\n***\n{d}", tmp_path / "a", "m")) == 3
    assert len(save_split(f"Document 1\n{d}\n\n**Document 2**\n{d}", tmp_path / "b", "m")) == 2
    with pytest.raises(ValueError):
        save_split(" ".join(["word"] * 1500), tmp_path / "c", "m")
    assert not (tmp_path / "c" / "manifest.csv").exists()


def test_manifest_without_trailing_newline(tmp_path):
    d = " ".join(["word"] * 130)
    (tmp_path / "manifest.csv").write_text("file,model,edit_level,register\nold.txt,x,unedited,a blog post")
    save_split(d, tmp_path, "m")
    lines = (tmp_path / "manifest.csv").read_text().splitlines()
    assert lines[1] == "old.txt,x,unedited,a blog post" and lines[2].startswith("m_01.txt,m,unedited")


def test_label_line_is_removed_and_used_for_register(tmp_path):
    d = " ".join(["word"] * 130)
    save_split(f"Document 1: Blog post — Reducing churn\n{d}\n====\nDocument 2: Chapter from a business book — Delegation\n{d}", tmp_path, "m")
    assert not (tmp_path / "m_01.txt").read_text().startswith("Document")
    rows = (tmp_path / "manifest.csv").read_text().splitlines()
    assert rows[1].endswith("a blog post") and rows[2].endswith("a chapter of a business book")


def test_numbering_continues_after_the_highest_existing_file(tmp_path):
    d = " ".join(["word"] * 130)
    (tmp_path / "m_05.txt").write_text("old")  # a gap below it (m_01 to m_04) is not filled
    got = save_split(f"{d}\n====\n{d}", tmp_path, "m")
    assert got == ["m_06.txt", "m_07.txt"]
    assert "m_05.txt" in (tmp_path / "m_05.txt").name  # the existing file is untouched
    assert (tmp_path / "m_05.txt").read_text() == "old"
