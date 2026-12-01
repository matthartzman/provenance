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
    mode: str = typer.Option("fast", help="fast (CPU) or deep (contrastive, GPU recommended)."),
) -> None:
    """Score the manuscript and write a reviewed copy with comments."""
    _planned("milestones 2-4")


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
