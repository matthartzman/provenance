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
