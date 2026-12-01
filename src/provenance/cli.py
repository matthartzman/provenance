"""Command-line interface. Run `provenance --help`."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from .integrity import check_docx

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
