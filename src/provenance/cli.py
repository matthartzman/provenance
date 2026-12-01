"""Command-line interface. Run `provenance --help`."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from rich.table import Table

from .docx_io import DocxIntegrityError, load
from .integrity import check_docx
from .roundtrip import verify_roundtrip

app = typer.Typer(
    help="Local AI-writing detection and remediation for DOCX manuscripts.",
    no_args_is_help=True,
)
console = Console()


@app.command()
def check(
    manuscript: Path,
    source: Optional[Path] = typer.Option(
        None, help="Original file (for example in OneDrive) to compare the size against."
    ),
) -> None:
    """Check a DOCX for truncation, corruption or a cloud-only placeholder."""
    expected = source.stat().st_size if source else None
    report = check_docx(manuscript, expected)
    if report.ok:
        console.print(f"[green]OK[/green] {manuscript}")
        return
    for problem in report.problems:
        console.print(f"[red]FAIL[/red] {problem}")
    raise typer.Exit(1)


@app.command()
def inspect(
    manuscript: Path,
    headings: bool = typer.Option(False, help="List the headings (level and first 70 characters)."),
) -> None:
    """Show what the parser sees: paragraphs, words, tables, headings, styles."""
    try:
        parsed = load(manuscript)
    except DocxIntegrityError as exc:
        console.print(f"[red]FAIL[/red] {exc}")
        raise typer.Exit(1)
    st = parsed.stats()
    summary = Table(title=str(manuscript.name), show_header=False)
    for label, value in [
        ("Paragraphs", f"{st['paragraphs']:,} ({st['empty_paragraphs']:,} empty)"),
        ("Words", f"{st['words']:,}"),
        ("Tables", f"{st['tables']:,}"),
        ("Headings", f"{st['headings']:,} (TOC lines: {st['toc_paragraphs']:,})"),
        ("With Word paragraph ID", f"{st['with_paragraph_id']:,} of {st['paragraphs']:,}"),
        ("Header/footer parts (not scanned)", f"{st['header_footer_parts']:,}"),
        ("Longest / median paragraph", f"{st['longest_paragraph_words']} / {st['median_paragraph_words']} words"),
    ]:
        summary.add_row(label, value)
    console.print(summary)
    kinds = Table("Kind", "Paragraphs", "Words")
    for kind, k in st["by_kind"].items():
        kinds.add_row(kind, f"{k['paragraphs']:,}", f"{k['words']:,}")
    console.print(kinds)
    styles = Table("Style", "Paragraphs")
    for name, n in list(st["styles"].items())[:12]:
        styles.add_row(name, f"{n:,}")
    console.print(styles)
    if headings:
        for b in parsed.headings():
            console.print(f"  H{b.heading_level} {b.text.strip()[:70]}")


@app.command()
def roundtrip(
    manuscript: Path,
    sample: int = typer.Option(20, help="Paragraphs to annotate in the test copy."),
    seed: int = typer.Option(0, help="Random seed for the sample."),
    keep: Optional[Path] = typer.Option(None, help="Save the annotated test copy here."),
) -> None:
    """Prove that annotating changes nothing except comments and highlights."""
    result = verify_roundtrip(manuscript, sample=sample, seed=seed, keep=keep)
    if result.ok:
        console.print(
            f"[green]PASS[/green] {result.paragraphs:,} paragraphs, {result.words:,} words, "
            f"{result.annotated} comments added, {result.seconds:.1f}s. The source file is unchanged."
        )
        if result.output:
            console.print(f"Test copy: {result.output}")
        return
    for problem in result.problems:
        console.print(f"[red]FAIL[/red] {problem}")
    raise typer.Exit(1)


def _planned(milestone: str) -> None:
    console.print(f"[yellow]Not built yet[/yellow]: planned for {milestone}.")
    raise typer.Exit(2)


@app.command("import-mail")
def import_mail(export: Path) -> None:
    """Build the voice profile from a sent-mail export (MBOX, PST or EML folder)."""
    _planned("milestone 3")


@app.command()
def inventory(
    folder: Path = typer.Argument(..., help="Folder to scan, e.g. your synced OneDrive."),
    before: str = typer.Option("2024-01-01", help="Only files saved before this date (YYYY-MM-DD)."),
    skip: Optional[list[str]] = typer.Option(None, help="Skip folders or files whose name contains this text. Repeatable."),
    no_default_skips: bool = typer.Option(False, "--no-default-skips", help="Also read folders normally skipped (keys, passwords, taxes, the book drafts)."),
    min_words: int = typer.Option(800, help="Shortest file listed as a candidate."),
    out: Path = typer.Option(Path("reports/inventory.csv"), help="Where to write the full list."),
) -> None:
    """List every Word file under a folder with dates, words, authors and prose hints. Runs locally."""
    from .inventory import DEFAULT_SKIPS, build_inventory, candidates

    if not folder.is_dir():
        console.print(f"[red]FAIL[/red] folder not found: {folder}")
        raise typer.Exit(1)
    with console.status("Reading Word files..."):
        inv = build_inventory(folder, before=before, skips=() if no_default_skips else DEFAULT_SKIPS, extra_skips=skip or ())
    target = inv.write_csv(out)
    by_status: dict[str, int] = {}
    for r in inv.rows:
        by_status[r.status] = by_status.get(r.status, 0) + 1
    console.print(
        f"[green]{len(inv.rows)} files saved before {before}[/green] ({inv.newer_than_cutoff} newer files not listed). "
        + ", ".join(f"{k}: {v}" for k, v in sorted(by_status.items()))
        + f"\nFull list: {target}"
    )
    top = candidates(inv, min_words=min_words)
    t = Table("Saved", "Words", "Pages", "Tables", "Creator / last saved by", "Hints", "File")
    for r in top[:40]:
        hints = []
        if r.markdown_marks:
            hints.append(f"markdown x{r.markdown_marks}")
        if r.lexicon_per_1000 >= 8:
            hints.append(f"AI phrasing {r.lexicon_per_1000:g}/1000")
        if r.italic_words:
            hints.append(f"{r.italic_words:,} italic words")
        if r.tracked_changes:
            hints.append("tracked changes")
        if r.dates_disagree:
            hints.append("dates disagree")
        t.add_row(r.word_saved or r.file_modified, f"{r.words:,}", str(r.pages or "?"), f"{int(r.table_share * 100)}%",
                  f"{r.creator[:14]} / {r.last_modified_by[:14]}", ", ".join(hints), Path(r.path).name[:48])
    console.print(t)
    console.print(f"{len(top)} candidates of {min_words}+ words with at most half the text in tables (top 40 shown; all in the CSV).")


@app.command("import-other")
def import_other(
    folder: Path = typer.Argument(Path("calibration/other"), help="Folder with manifest.csv and the text files."),
    max_year: int = typer.Option(2021, help="Latest year accepted; later text may contain AI help."),
) -> None:
    """Check other people's writing (stratum E): what will be used and what is skipped, and why."""
    from .corpus import load_other_corpus

    corpus = load_other_corpus(folder, max_year=max_year)
    console.print(
        f"[green]{len(corpus.samples)} windows[/green] from {corpus.sources()} files, {corpus.words:,} words usable "
        "(kept separate from your own voice; never used for your style baseline)."
    )
    if corpus.skipped:
        t = Table("File", "Skipped because")
        for name, reason in corpus.skipped:
            t.add_row(name, reason)
        console.print(t)
    if corpus.unlisted:
        console.print("[yellow]In the folder but not in manifest.csv (ignored):[/yellow] " + ", ".join(corpus.unlisted))
    if not corpus.samples:
        raise typer.Exit(1)


@app.command("import-linkedin")
def import_linkedin(export: Path) -> None:
    """Build the voice profile from your LinkedIn data export (Shares.csv, Articles)."""
    _planned("milestone 3")


@app.command()
def calibrate(
    own: Path = typer.Option(..., help="Folder of your known-own writing."),
    generate_ai: bool = typer.Option(False, help="Generate matched AI samples through the API."),
) -> None:
    """Fit thresholds on your own writing."""
    _planned("milestone 3")


@app.command()
def scan(
    manuscript: Path,
    mode: str = typer.Option("fast", help="fast (CPU). deep (contrastive) arrives in milestone 5."),
    model: str = typer.Option("Qwen/Qwen2.5-0.5B", help="Language model for the surprisal signal."),
    no_model: bool = typer.Option(False, "--no-model", help="Skip the surprisal signal (no model download)."),
    profile: Optional[Path] = typer.Option(None, help="Style profile built from your own writing (milestone 3)."),
    out: Path = typer.Option(Path("reports"), help="Folder for the signals report."),
    include_section: Optional[list[str]] = typer.Option(None, help="Score sections whose title contains this text, even if normally skipped."),
    exclude_section: Optional[list[str]] = typer.Option(None, help="Skip sections whose title contains this text."),
    grid_min_words: int = typer.Option(20, help="Smallest table-grid cell (in words) that counts as prose."),
) -> None:
    """Score every window of the manuscript and write a signals report (no comments yet)."""
    from rich.progress import Progress

    from .scan import run_scan
    from .segment import SegmentConfig
    from .signals.style import StyleProfile
    from .signals.surprisal import HFScorer, ScorerUnavailable

    if mode != "fast":
        console.print("[yellow]Deep mode is planned for milestone 5; running fast mode.[/yellow]")
    check = check_docx(manuscript)
    if not check.ok:
        for problem in check.problems:
            console.print(f"[red]FAIL[/red] {problem}")
        raise typer.Exit(1)

    scorer = None
    if not no_model:
        try:
            with console.status(f"Loading {model} (first run downloads it)..."):
                scorer = HFScorer(model)
        except ScorerUnavailable as exc:
            console.print(f"[yellow]Surprisal skipped:[/yellow] {exc}")
    cfg = SegmentConfig(
        grid_cell_min_words=grid_min_words,
        include_titles=tuple(include_section or ()),
        exclude_titles=tuple(exclude_section or ()),
    )
    with Progress(console=console) as bar:
        task = bar.add_task("Scoring windows", total=None)
        report = run_scan(
            manuscript,
            scorer=scorer,
            profile=StyleProfile.load(profile) if profile else None,
            config=cfg,
            progress=lambda done, total: bar.update(task, total=total, completed=done),
        )
    target = report.write(out / f"{manuscript.stem}.signals.json")

    m = report.meta
    console.print(
        f"[green]Done[/green] in {m['seconds_total']}s: {m['windows_scored']} windows scored "
        f"({m['words_scored']:,} of {m['words_total']:,} words), "
        f"{m['windows_insufficient']} too short to score. Report: {target}"
    )
    sec = Table("Section", "Status", "Words", "Scored", "Windows")
    for s in report.sections:
        sec.add_row(s["title"][:46], s["status"], f"{s['words']:,}", f"{s['scored_words']:,}", str(s["windows"]))
    console.print(sec)
    exc = Table("Skipped because", "Paragraphs", "Words")
    for reason, v in sorted(report.excluded.items(), key=lambda kv: -kv[1]["words"]):
        exc.add_row(reason, f"{v['paragraphs']:,}", f"{v['words']:,}")
    console.print(exc)
    for note in report.trail["notes"]:
        console.print(f"[yellow]Note:[/yellow] {note}")


@app.command()
def rescan(reviewed: Path) -> None:
    """Re-score edited paragraphs and read your comment replies."""
    _planned("milestone 4")


@app.command()
def disclose(reviewed: Path) -> None:
    """Write the disclosure statement and integrity report."""
    _planned("milestone 5")


@app.command("check-ready")
def check_ready(reviewed: Path) -> None:
    """Fail while any flag is unresolved."""
    _planned("milestone 5")


if __name__ == "__main__":
    app()
