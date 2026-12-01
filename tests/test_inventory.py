import os
from datetime import datetime

from docx import Document
from typer.testing import CliRunner

from conftest import words
from provenance.cli import app
from provenance.inventory import build_inventory, candidates


def make(path, n_paragraphs=6, saved="2019-05-01", author="Matt", last="Matt", extra=None, table=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    d = Document()
    for i in range(n_paragraphs):
        d.add_paragraph(words(60, f"p{i}x"))
    if extra:
        d.add_paragraph(extra)
    if table:
        t = d.add_table(rows=1, cols=1)
        t.cell(0, 0).text = words(600, "tbl")
    d.core_properties.author, d.core_properties.last_modified_by = author, last
    d.core_properties.modified = datetime.fromisoformat(saved)
    d.save(path)
    ts = datetime.fromisoformat(saved).timestamp()
    os.utime(path, (ts, ts))


def tree(tmp_path):
    make(tmp_path / "Reports" / "essay.docx")
    make(tmp_path / "Reports" / "new.docx", saved="2025-02-01")
    make(tmp_path / "Reports" / "joint.docx", author="Matt", last="Someone Else")
    make(tmp_path / "Reports" / "ai.docx", extra="### Heading\n- **Key point**: moreover, we delve into a tapestry")
    make(tmp_path / "Reports" / "boxes.docx", n_paragraphs=1, table=True)
    make(tmp_path / "Recovery Keys" / "secret.docx")  # skipped folder
    make(tmp_path / "Reports" / "Recovery Keys.docx")  # skipped by name
    for name, data in (("old.doc", b"legacy"), ("broken.docx", b"not a zip")):
        f = tmp_path / "Reports" / name
        f.write_bytes(data)
        os.utime(f, (datetime(2018, 1, 1).timestamp(),) * 2)
    recent = tmp_path / "Reports" / "recent.doc"  # a legacy file newer than the cutoff is left out too
    recent.write_bytes(b"legacy")
    os.utime(recent, (datetime(2025, 1, 1).timestamp(),) * 2)
    (tmp_path / "Reports" / "~$essay.docx").write_bytes(b"lock file")
    return tmp_path


def by_name(inv):
    return {os.path.basename(r.path): r for r in inv.rows}


def test_inventory_lists_every_file_with_a_status(tmp_path):
    inv = build_inventory(tree(tmp_path), before="2024-01-01")
    rows = by_name(inv)
    assert set(rows) == {"essay.docx", "joint.docx", "ai.docx", "boxes.docx", "old.doc", "broken.docx", "Recovery Keys.docx"}
    assert rows["essay.docx"].status == "ok" and rows["essay.docx"].words == 360
    assert rows["old.doc"].status == "legacy-doc" and rows["broken.docx"].status == "damaged"
    assert rows["Recovery Keys.docx"].status == "skipped"  # listed, never opened
    assert not any("secret" in r.path for r in inv.rows)  # skipped folder is not entered
    assert inv.newer_than_cutoff == 2  # new.docx and recent.doc


def test_inventory_records_authorship_and_prose_hints(tmp_path):
    rows = by_name(build_inventory(tree(tmp_path)))
    assert (rows["essay.docx"].creator, rows["essay.docx"].last_modified_by) == ("Matt", "Matt")
    assert rows["joint.docx"].last_modified_by == "Someone Else"
    assert rows["essay.docx"].markdown_marks == 0 and rows["ai.docx"].markdown_marks >= 2
    assert rows["ai.docx"].lexicon_per_1000 > rows["essay.docx"].lexicon_per_1000
    assert rows["boxes.docx"].table_share > 0.8


def test_candidates_need_length_and_mostly_prose(tmp_path):
    names = [os.path.basename(r.path) for r in candidates(build_inventory(tree(tmp_path)), min_words=300)]
    assert "essay.docx" in names and "boxes.docx" not in names and "old.doc" not in names


def test_default_skips_can_be_switched_off(tmp_path):
    inv = build_inventory(tree(tmp_path), skips=())
    assert any("secret.docx" in r.path for r in inv.rows)


def test_cli_inventory_writes_the_csv(tmp_path):
    out = tmp_path / "out" / "inv.csv"
    res = CliRunner().invoke(app, ["inventory", str(tree(tmp_path / "docs")), "--min-words", "300", "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert out.exists() and "essay.docx" in out.read_text(encoding="utf-8-sig")
    assert CliRunner().invoke(app, ["inventory", str(tmp_path / "nope")]).exit_code == 1


def test_locked_csv_falls_back_to_a_timestamped_file(tmp_path, monkeypatch):
    import builtins

    from provenance import inventory as inv_module

    inv = build_inventory(tree(tmp_path / "docs"))
    target = tmp_path / "out" / "inventory.csv"
    real_open = builtins.open

    def locked_open(path, *a, **k):
        if str(path) == str(target):
            raise PermissionError(13, "Permission denied")
        return real_open(path, *a, **k)

    monkeypatch.setattr(inv_module, "open", locked_open, raising=False)
    written = inv.write_csv(target)
    assert written != target and written.name.startswith("inventory-") and written.exists()
