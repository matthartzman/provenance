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


@app.callback()
def _main() -> None:
    """Set PROVENANCE_STALL=60 to print where a stuck command is waiting, every 60 seconds."""
    import os

    secs = os.environ.get("PROVENANCE_STALL", "").strip()
    if secs.isdigit() and int(secs) > 0:
        import faulthandler

        faulthandler.dump_traceback_later(int(secs), repeat=True)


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
    around: Optional[str] = typer.Option(None, help="Show the structure (kind, style, level, words; no text) of the paragraphs after each heading containing this text."),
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
    if around:
        body = [b for b in parsed.blocks if b.part == "body"]
        hits = [i for i, b in enumerate(body) if b.heading_level is not None and around.lower() in b.text.lower()]
        if not hits:
            console.print(f"[yellow]No heading contains {around!r}[/yellow]")
        for h in hits:
            console.print(f"Heading at position {h} (index {body[h].index}): H{body[h].heading_level} {body[h].text.strip()[:70]}")
            t = Table("Pos", "Index", "Kind", "Style", "Level", "Words", "TOC")
            for i in range(h + 1, min(h + 7, len(body))):
                b = body[i]
                t.add_row(str(i), str(b.index), b.kind, b.style_name or "", str(b.heading_level or ""), str(b.word_count), "yes" if b.is_toc else "")
            console.print(t)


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


@app.command("extract-sent")
def extract_sent_cmd(
    export: Path = typer.Argument(..., help="The big MBOX from Google Takeout (e.g. All mail Including Spam and Trash.mbox)."),
    out: Path = typer.Option(Path("calibration/mail/Sent.mbox"), help="Where to write the Sent-only copy."),
    my_address: Optional[list[str]] = typer.Option(None, help="Your address, if the export has no Gmail labels. Repeatable."),
) -> None:
    """Copy only the mail you sent out of a large export, once, so the big file can be deleted."""
    from .mail import extract_sent

    if not export.is_file():
        console.print(f"[red]FAIL[/red] file not found: {export}")
        raise typer.Exit(1)
    if out.exists():
        console.print(f"[red]FAIL[/red] {out} already exists; move it or choose another --out")
        raise typer.Exit(1)
    with console.status("Scanning (a multi-gigabyte export takes a few minutes)...") as status:
        copied, scanned = extract_sent(export, out, my_address or (), lambda n, c: status.update(f"Scanned {n:,} messages, {c:,} sent by you..."))
    console.print(
        f"[green]Copied {copied:,} of {scanned:,} messages[/green] to {out} ({out.stat().st_size / 1e6:,.0f} MB). "
        "The big export is no longer needed; delete it when you are happy. Nothing was uploaded."
    )
    if not copied:
        raise typer.Exit(1)


@app.command("import-mail")
def import_mail(
    export: Path = typer.Argument(..., help="MBOX file from Google Takeout (Mail, Sent label only)."),
    stratum: str = typer.Option("A", help="A = before 2022, B = 2022 to 2024."),
    date_from: Optional[str] = typer.Option(None, help="Earliest date (YYYY-MM-DD). Default: stratum A none, B 2022-01-01."),
    date_limit: Optional[str] = typer.Option(None, help="Dates before this only. Default: A 2022-01-01, B 2025-01-01."),
    my_address: Optional[list[str]] = typer.Option(None, help="Your address, if the export has no Gmail labels. Repeatable."),
) -> None:
    """Check your sent mail (strata A and B): what will be used, what is skipped and why. Runs locally."""
    from .mail import load_mail

    stratum = stratum.upper()
    if stratum not in ("A", "B"):
        console.print("[red]FAIL[/red] stratum must be A or B")
        raise typer.Exit(1)
    date_from = date_from or ("2022-01-01" if stratum == "B" else None)
    date_limit = date_limit or ("2022-01-01" if stratum == "A" else "2025-01-01")
    if not export.is_file():
        console.print(f"[red]FAIL[/red] file not found: {export}")
        raise typer.Exit(1)
    with console.status("Reading mail...") as status:
        tick = lambda n, k: status.update(f"Indexing {export.name} (first time only): {n:,} messages checked, {k:,} sent by you")
        c = load_mail(export, stratum, date_from, date_limit, my_address or (), progress=tick)
    console.print(
        f"[green]{len(c.samples)} windows[/green] from {c.messages_kept} of your messages, {c.words:,} words "
        f"(stratum {stratum}, {date_from or 'start'} to {date_limit}). Text is read in memory only."
    )
    t = Table("Skipped because", "Messages")
    for reason, n in c.skipped.most_common():
        t.add_row(reason, f"{n:,}")
    console.print(t)
    if not c.samples:
        raise typer.Exit(1)


@app.command()
def sources(
    file: Path = typer.Argument(Path("calibration/sources.yaml"), help="Your sources list (see docs/calibration-sources.example.yaml)."),
) -> None:
    """Read every calibration source and report usable words per stratum, and what is still missing."""
    from .sources import collect, summarize

    if not file.is_file():
        console.print(f"[red]FAIL[/red] {file} not found: copy docs/calibration-sources.example.yaml there and edit it")
        raise typer.Exit(1)
    with console.status("Reading sources (a large mail export is slow the first time only)...") as status:
        c = collect(file, progress=status.update)
    s = summarize(c)
    t = Table("Stratum", "Windows", "Words", "Sources")
    labels = {"A": "A  mail before 2022", "B": "B  mail/docs 2022-2024", "D": "D  your documents", "E": "E  other people's writing", "AI": "AI text", "B (test only)": "B  mail 2022-24 (test only)", "A (test only)": "A  mail (test only)", "D (test only)": "D  documents (test only)"}
    for k in ("A", "B", "D", "E", "AI", "A (test only)", "B (test only)", "D (test only)"):
        v = s["strata"].get(k)
        if v is None and "test" in k:
            continue
        t.add_row(labels[k], f"{v['windows']:,}" if v else "0", f"{v['words']:,}" if v else "0", str(v["sources"]) if v else "0")
    console.print(t)
    console.print(f"{s['duplicates_removed']} near-duplicate windows removed (versions of one document, repeated mail).")
    for check, ok in s["checks"].items():
        console.print(("[green]ok[/green]      " if ok else "[red]missing[/red] ") + check)
    if c.skipped:
        sk = Table("Source", "Skipped because")
        for name, reason in c.skipped[:60]:
            sk.add_row(name[:60], reason)
        console.print(sk)
    if not all(s["checks"].values()):
        raise typer.Exit(1)


@app.command("generate-ai")
def generate_ai(
    count: int = typer.Option(40, help="How many AI-written samples to make."),
    backend: str = typer.Option("ollama", help="ollama (local, no key) or anthropic (API key needed)."),
    model: Optional[str] = typer.Option(None, help="Model name, e.g. one shown by `ollama list`. Anthropic default: claude-sonnet-5-5."),
    host: str = typer.Option("http://localhost:11434", help="Ollama address."),
    list_models: bool = typer.Option(False, "--list-models", help="Show the models installed in Ollama and stop."),
    folder: Path = typer.Option(Path("calibration/ai"), help="Where to save them."),
    seed: int = typer.Option(0, help="Change this to get different topics when you run it again."),
    timeout: float = typer.Option(900, help="Seconds to wait for one sample (slow CPUs and big models need more)."),
    yes: bool = typer.Option(False, "--yes", help="Do not ask before generating."),
) -> None:
    """Make AI-written calibration text from generic topic prompts. No text of yours is used."""
    import os

    from .aigen import OllamaError, build_requests, claude_http_completer, estimate_output_tokens, generate, ollama_completer, ollama_models

    if backend not in ("ollama", "anthropic"):
        console.print("[red]FAIL[/red] backend must be ollama or anthropic")
        raise typer.Exit(1)
    if backend == "ollama":
        try:
            installed = ollama_models(host)
        except OllamaError as exc:
            console.print(f"[red]FAIL[/red] {exc}. Start Ollama, or pass --host.")
            raise typer.Exit(1)
        if list_models:
            console.print("Installed models: " + (", ".join(installed) or "(none: run `ollama pull <model>`)"))
            raise typer.Exit(0)
        if not model:
            console.print("[red]FAIL[/red] choose a model with --model. Installed: " + (", ".join(installed) or "(none)"))
            raise typer.Exit(1)
        if model not in installed and f"{model}:latest" not in installed:
            console.print(f"[red]FAIL[/red] {model} is not installed. Installed: {', '.join(installed) or '(none)'}")
            raise typer.Exit(1)
        where = f"your local Ollama ({host}); nothing leaves your PC"
    else:
        from .addin import install
        from .addin.keystore import load_key

        model = model or "claude-sonnet-5-5"
        key = load_key(install.ADDIN_HOME) or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            console.print("[red]FAIL[/red] no Anthropic API key yet: run `uv run provenance api-key` and paste it once")
            raise typer.Exit(1)
        where = "the Anthropic API (generic topic prompts only; costs API tokens, counted on this PC)"
    reqs = build_requests(count, seed)
    console.print(
        f"{count} samples from {model} via {where}: about {estimate_output_tokens(reqs):,} tokens of output, "
        f"saved to {folder}. On a CPU this can take a while."
    )
    if not yes and not typer.confirm("Continue?"):
        raise typer.Exit(0)
    if backend == "ollama":
        complete = ollama_completer(model, host, timeout=timeout)
    else:
        from .addin.usage import record_usage

        complete = claude_http_completer(model, key, timeout=timeout, max_tokens=4000,  # room for its reasoning and a full sample
                                         on_usage=lambda m, u: record_usage(install.ADDIN_HOME, m, u, "calibration samples"))
    try:
        with console.status("Generating (one sample at a time)...") as status:
            written = generate(folder, count, complete, model, seed, progress=lambda i, n: status.update(f"Generating sample {i + 1} of {n} with {model}..."))
    except OllamaError as exc:
        console.print(f"[red]FAIL[/red] {exc}")
        raise typer.Exit(1)
    console.print(
        f"[green]Saved {len(written)} files[/green] and manifest.csv in {folder}. For a mix of generators, run it again "
        "with a different --model and --seed. To model lightly edited AI text, edit a few files and set edit_level to light."
    )


@app.command()
def recalibrate(
    sources: Path = typer.Argument(Path("calibration/sources.yaml"), help="Your sources list."),
    installed: Path = typer.Option(Path("calibration/model.json"), help="The calibration in use."),
    max_per_stratum: int = typer.Option(300, help="As for calibrate; 300 matches the installed calibration."),
) -> None:
    """Build a candidate calibration and install it only if it is better and loses nothing (see recalibrate.py)."""
    import json

    from .recalibrate import append_log, install_if_better, log_row, summary

    current = json.loads(installed.read_text(encoding="utf-8")) if installed.exists() else {}
    candidate = installed.with_name("model_candidate.json")
    try:
        calibrate(sources=sources, model=current.get("surprisal_model") or "Qwen/Qwen2.5-0.5B", no_model=False,
                  out=candidate, cache=installed.with_name("feature_cache.jsonl"), folds=5,
                  max_per_stratum=max_per_stratum, seed=0, window_words=int(current.get("window_words") or 300),
                  baseline=installed if installed.exists() else None, weighting=current.get("weighting", "generator"))
    except typer.Exit:
        pass  # calibrate stops with an error when a check fails; the candidate is still written and compared here
    if not candidate.exists():
        console.print("[red]FAIL[/red] no candidate was built; see the messages above")
        raise typer.Exit(1)
    ok, why, backup = install_if_better(installed, candidate)
    s = summary(json.loads(installed.read_text(encoding="utf-8")) if ok else json.loads(candidate.read_text(encoding="utf-8")))
    log = installed.parent.parent / "reports" / "calibration_log.csv"
    append_log(log, log_row(s, ok, why))
    if ok:
        console.print(f"[green]Installed[/green] the new calibration: {' '.join(why)}." + (f" The old one is kept as {backup}." if backup else ""))
        console.print("Restart the add-in service and Rescan to use it.")
    else:
        console.print(f"[yellow]Kept[/yellow] the installed calibration: {' '.join(why)}. The candidate is in {candidate}.")
    console.print(f"Logged in {log} (numbers only).")


@app.command("api-key")
def api_key(
    status: bool = typer.Option(False, "--status", help="Say whether a key is saved, and its last four characters."),
    forget: bool = typer.Option(False, "--forget", help="Delete the saved key."),
) -> None:
    """Save your Anthropic API key once, typed hidden; kept encrypted for your Windows account (the add-in uses it too)."""
    from .addin import install
    from .addin.keystore import can_store, forget_key, load_key, save_key

    if forget:
        forget_key(install.ADDIN_HOME)
        console.print("Saved key deleted.")
        return
    if status:
        key = load_key(install.ADDIN_HOME)
        console.print(f"A key is saved, ending {key[-4:]}." if key else "No key is saved.")
        return
    if not can_store():
        console.print("[red]FAIL[/red] keys are kept with Windows' own encryption; set ANTHROPIC_API_KEY instead")
        raise typer.Exit(1)
    key = typer.prompt("Paste your Anthropic API key (it will not show)", hide_input=True).strip()
    if any(c.isspace() for c in key) or len(key) < 20:
        console.print("[red]FAIL[/red] that does not look like an Anthropic API key")
        raise typer.Exit(1)
    save_key(install.ADDIN_HOME, key)
    console.print(f"[green]Saved[/green] the key ending {key[-4:]}, encrypted for your Windows account. You will not be asked again unless it changes.")


@app.command("split-ai")
def split_ai(
    reply: Path = typer.Argument(..., help="Text file holding the whole chatbot reply (documents separated by lines of ====)."),
    model: str = typer.Option(..., help="Who wrote it, e.g. chatgpt or gemini. Used for the held-out-generator test."),
    folder: Path = typer.Option(Path("calibration/ai"), help="Where the AI samples live."),
    edit_level: str = typer.Option("unedited", help="unedited, light or heavy."),
) -> None:
    """Split one pasted chatbot reply into sample files and add them to the AI manifest."""
    from .splitai import save_split

    if not reply.is_file():
        console.print(f"[red]FAIL[/red] file not found: {reply}")
        raise typer.Exit(1)
    try:
        written = save_split(reply.read_text(encoding="utf-8-sig", errors="replace"), folder, model, edit_level)
    except ValueError as exc:
        console.print(f"[red]FAIL[/red] {exc} Nothing was saved. Add a line containing only ==== between documents and run again.")
        raise typer.Exit(1)
    if not written:
        console.print("[red]FAIL[/red] no documents of 120+ words found. Separate documents with a line containing only ====")
        raise typer.Exit(1)
    console.print(f"[green]Saved {len(written)} files[/green] ({written[0]} to {written[-1]}) in {folder} and added them to manifest.csv.")


@app.command()
def inventory(
    folder: Path = typer.Argument(..., help="Folder to scan, e.g. your synced OneDrive."),
    before: str = typer.Option("2024-01-01", help="Only files saved before this date (YYYY-MM-DD)."),
    skip: Optional[list[str]] = typer.Option(None, help="Skip folders or files whose name contains this text. Repeatable."),
    no_default_skips: bool = typer.Option(False, "--no-default-skips", help="Also read folders normally skipped (keys, passwords, taxes, the book drafts)."),
    min_words: int = typer.Option(800, help="Shortest file listed as a candidate."),
    out: Path = typer.Option(Path("reports/inventory.csv"), help="Where to write the full list."),
) -> None:
    """List every Word file under a folder with dates, words, authors and prose hints. Runs locally.

    Example (PowerShell): provenance inventory "$env:OneDrive" --before 2024-01-01 --min-words 1000
    """
    import datetime as _dt

    from .inventory import DEFAULT_SKIPS, build_inventory, candidates

    try:
        _dt.date.fromisoformat(before)
    except ValueError:
        console.print(f"[red]FAIL[/red] --before must be a date like 2024-01-01, got: {before}")
        raise typer.Exit(1)
    if not folder.is_dir():
        console.print(f"[red]FAIL[/red] folder not found: {folder}")
        raise typer.Exit(1)
    with console.status("Reading Word files..."):
        inv = build_inventory(folder, before=before, skips=() if no_default_skips else DEFAULT_SKIPS, extra_skips=skip or ())
    target = inv.write_csv(out)
    if target != out:
        console.print(f"[yellow]{out.name} is open in another program (probably Excel), so the list was saved as {target.name} instead.[/yellow]")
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
    sources: Path = typer.Argument(Path("calibration/sources.yaml"), help="Your sources list."),
    model: str = typer.Option("Qwen/Qwen2.5-0.5B", help="Language model for the surprisal signal (scan must use the same one)."),
    no_model: bool = typer.Option(False, "--no-model", help="Calibrate without the surprisal signal (weaker)."),
    out: Path = typer.Option(Path("calibration/model.json"), help="Where to save the calibration (numbers only)."),
    cache: Path = typer.Option(Path("calibration/feature_cache.jsonl"), help="Cache of computed features (hashes and numbers, no text)."),
    folds: int = typer.Option(5, help="Cross-validation folds."),
    max_per_stratum: Optional[int] = typer.Option(None, help="Use at most this many windows per stratum (even across sources). 300 is a good first run."),
    seed: int = typer.Option(0),
    window_words: int = typer.Option(150, help="Words per scored window. Longer windows (for example 300) separate AI from human text better; the scan then uses the same size."),
    baseline: Optional[Path] = typer.Option(None, hidden=True, help="The installed calibration, to compare on the same windows (recalibrate sets this)."),
    weighting: str = typer.Option("generator", help="Balance AI text per generator, or per maker ('family': Claude, OpenAI, Google, Perplexity, local models)."),
) -> None:
    """Fit calibrated scores on your writing, set the 1% threshold, and test the milestone gates."""
    import json

    from rich.progress import Progress

    from .calibrate import CACHE_LEXICON_SALT, CalibrationError, FeatureCache, build_rows, cap_samples, fit_and_evaluate
    from .signals.lexicon import load_lexicon
    from .signals.surprisal import HFScorer, ScorerUnavailable
    from .sources import collect, summarize

    if not sources.is_file():
        console.print(f"[red]FAIL[/red] {sources} not found: copy docs/sources.starter.yaml there and edit it")
        raise typer.Exit(1)
    with console.status("Reading sources...") as status:
        c = collect(sources, window_words=window_words, progress=status.update)
    s = summarize(c)
    console.print(
        "Windows by stratum: " + ", ".join(f"{k} {v['windows']} ({v['words']:,} words)" for k, v in sorted(s["strata"].items()))
    )
    if max_per_stratum:
        c.own, c.other, c.test = (cap_samples(x, max_per_stratum, seed) for x in (c.own, c.other, c.test))  # AI windows are few and are never capped
        console.print(f"Using at most {max_per_stratum} windows per stratum (drawn evenly across sources; the same seed gives the same draw).")
    scorer = None
    if not no_model:
        try:
            with console.status(f"Loading {model}..."):
                scorer = HFScorer(model)
        except ScorerUnavailable as exc:
            console.print(f"[red]FAIL[/red] {exc} (or pass --no-model)")
            raise typer.Exit(1)
    lex = load_lexicon()
    fc = FeatureCache(cache, salt=f"{model if scorer else 'none'}|lex{CACHE_LEXICON_SALT}")
    with Progress(console=console) as bar:
        task = bar.add_task("Computing features (cached for next time)", total=None)
        rows = build_rows(c.own, c.other, c.ai, scorer, lex, fc, lambda d, t: bar.update(task, total=t, completed=d), test=c.test)
    if weighting not in ("generator", "family"):
        console.print("[red]FAIL[/red] --weighting must be generator or family")
        raise typer.Exit(1)
    baseline_files, baseline_weighting = None, None
    if baseline is not None and baseline.is_file():
        from .recalibrate import installed_files
        from .sources import load_specs

        folders = [Path(sp.path) for sp in load_specs(sources) if sp.kind == "ai-folder"]
        base = json.loads(baseline.read_text(encoding="utf-8"))
        baseline_files, baseline_weighting = installed_files(base, folders), base.get("weighting", "generator")
    try:
        cal = fit_and_evaluate(rows, model if scorer else None, lex.version, folds=folds, seed=seed, window_words=window_words,
                               baseline_files=baseline_files, weighting=weighting, baseline_weighting=baseline_weighting)
    except CalibrationError as exc:
        console.print(f"[red]FAIL[/red] {exc}")
        raise typer.Exit(1)
    cal.save(out)
    (out.parent.parent / "reports").mkdir(exist_ok=True)
    (out.parent.parent / "reports" / "calibration.json").write_text(json.dumps(cal.metrics, indent=1), encoding="utf-8")

    m = cal.metrics
    flags_path = out.parent.parent / "reports" / "held_out_flags.csv"
    import csv as _csv

    with open(flags_path, "w", newline="", encoding="utf-8-sig") as fh:
        w = _csv.DictWriter(fh, fieldnames=["kind", "stratum", "source", "probability", "detail", "snippet"])
        w.writeheader()
        w.writerows(cal.held_out)
    console.print(
        f"{len(cal.held_out)} held-out windows to look at (human windows flagged, AI windows missed): {flags_path} "
        "(contains short snippets of your text; stays on your PC)."
    )
    console.print(f"[green]Saved[/green] {out}. Default threshold: probability above {cal.threshold:.2f} is flagged.")
    t = Table("Stratum", "Windows", "Flagged", "False-flag rate", "95% upper bound")
    names = {"A": "A  mail before 2022", "B": "B  mail/docs 2022-24", "D": "D  your documents", "E": "E  other people", "longform": "long-form (D + E)", "own": "your writing overall"}
    for k, v in m["false_flags"].items():
        t.add_row(names[k], str(v["windows"]), str(v["flagged"]), f"{v['rate']:.1%}", f"{v['upper95']:.1%}")
    console.print(t)
    for k, v in m.get("unlabelled", {}).items():
        console.print(
            f"Test only, never trained on ({k}): {v['flagged']} of {v['windows']} windows look AI-written ({v['share']:.1%}). "
            "These are not counted as false flags; review them in held_out_flags.csv."
        )
    r = Table("AI text", "Windows", "Caught")
    for lv, v in m["recall"].items():
        r.add_row(lv, str(v["windows"]), f"{v['rate']:.0%}")
    console.print(r)
    for name, v in m.get("recall_by_register", {}).items():
        console.print(f"AI text in the {name} register: {v['windows']} windows, {v['rate']:.0%} caught")
    console.print(
        f"AUROC {m['auroc']['all']:.3f}   calibration error {m['ece']:.3f}   passage F1 {m['splice_f1']['smoothed']:.2f} "
        f"(unsmoothed {m['splice_f1']['unsmoothed']:.2f})"
    )
    if m.get("modes"):
        mt = Table("Setting", "Your own windows flagged", "AI text caught", "Claude", "Threshold")
        for name, v in m["modes"].items():
            mt.add_row(name, f"{v['own_false_flag_rate']:.1%}", f"{v['recall']:.0%}", f"{v['by_generator'].get('claude', float('nan')):.0%}", f"{v['threshold']:.2f}")
        console.print(mt)
    if m.get("recall_tradeoff"):
        console.print("If you accept more false flags on your own writing -> AI text caught: " + "; ".join(
            f"{k} flagged: {v['recall']:.0%} (Claude {v['by_generator'].get('claude', float('nan')):.0%})" for k, v in m["recall_tradeoff"].items()))
    if m.get("recall_by_generator"):
        console.print("Caught, by generator: " + ", ".join(f"{g} {v['rate']:.0%} of {v['windows']}" for g, v in m["recall_by_generator"].items()))
    if m.get("auroc_unseen_generator"):
        console.print("On a generator it never saw (AUROC): " + ", ".join(f"{g} {v:.2f}" for g, v in m["auroc_unseen_generator"].items()))
    for item in m["confirm_authorship"]:
        console.print(f"[yellow]Confirm authorship:[/yellow] {item['source']} has {item['flagged_share']:.0%} of {item['windows']} windows flagged; re-confirm it or remove it.")
    info = (m.get("informational") or {}).get("longform_false_flags")
    if info:
        console.print(
            f"Informational (not graded): other people's and your long-form prose flagged {info['strict']:.1%} at strict and "
            f"{info['balanced']:.1%} at balanced ({info['windows']} windows). Polished professional writing can look like AI text."
        )
    if m.get("recall_balanced"):
        console.print("Recall at the balanced setting: " + ", ".join(f"{k} {v['rate']:.0%} of {v['windows']}" for k, v in m["recall_balanced"].items()))
    for gate, ok in cal.gates.items():
        console.print(("[green]PASS[/green]     " if ok else "[yellow]not measured[/yellow] " if ok is None else "[red]FAIL[/red]     ") + gate)
    if not cal.gates_passed:
        raise typer.Exit(1)


@app.command()
def scan(
    manuscript: Path,
    mode: str = typer.Option("fast", help="fast (CPU). deep (contrastive) arrives in milestone 5."),
    model: str = typer.Option("Qwen/Qwen2.5-0.5B", help="Language model for the surprisal signal."),
    no_model: bool = typer.Option(False, "--no-model", help="Skip the surprisal signal (no model download)."),
    profile: Optional[Path] = typer.Option(None, help="Style profile built from your own writing (milestone 3)."),
    calibration: Optional[Path] = typer.Option(None, help="Calibration from `provenance calibrate` (default: calibration/model.json if it exists)."),
    out: Path = typer.Option(Path("reports"), help="Folder for the signals report."),
    include_section: Optional[list[str]] = typer.Option(None, help="Score sections whose title contains this text, even if normally skipped."),
    exclude_section: Optional[list[str]] = typer.Option(None, help="Skip sections whose title contains this text."),
    grid_min_words: int = typer.Option(20, help="Smallest table-grid cell (in words) that counts as prose."),
    tables: bool = typer.Option(True, "--tables/--no-tables", help="Also score shorter table cells, joined into separate passages. Untested: the calibration covers prose only."),
    sensitivity: str = typer.Option("balanced", help="strict (about 1% of your own passages flagged), balanced (3%) or sensitive (5%)."),
    comments: bool = typer.Option(True, "--comments/--no-comments", help="Write a copy with Word comments on flagged passages (needs a calibration)."),
    suggest_rewrites: Optional[str] = typer.Option(None, "--suggest-rewrites", help="Add a draft rewrite of each flagged first paragraph in the comment, from this local Ollama model (for example llama3.1:8b). Slow on a CPU; nothing leaves your PC."),
    second_reader: Optional[str] = typer.Option(None, "--second-reader", help="Ask a Claude model (for example claude-sonnet-5-5) to explain and rewrite each flagged passage. SENDS the flagged passages to Anthropic; needs ANTHROPIC_API_KEY and `uv sync --extra api`."),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation before flagged text is sent with --second-reader."),
) -> None:
    """Score every window, write a signals report, and (with a calibration) a commented copy, a ledger and an HTML report."""
    from rich.progress import Progress

    from .scan import run_scan
    from .segment import SegmentConfig
    from .signals.style import StyleProfile
    from .signals.surprisal import HFScorer, ScorerUnavailable

    if sensitivity not in ("strict", "balanced", "sensitive"):
        console.print("[red]FAIL[/red] --sensitivity must be strict, balanced or sensitive")
        raise typer.Exit(1)
    if mode != "fast":
        console.print("[yellow]Deep mode is planned for milestone 5; running fast mode.[/yellow]")
    check = check_docx(manuscript)
    if not check.ok:
        for problem in check.problems:
            console.print(f"[red]FAIL[/red] {problem}")
        raise typer.Exit(1)

    from .calibrate import CalibratedModel

    cal_path = calibration or Path("calibration/model.json")
    cal = CalibratedModel.load(cal_path) if cal_path.is_file() else None
    if calibration and not cal:
        console.print(f"[red]FAIL[/red] calibration file not found: {calibration}")
        raise typer.Exit(1)
    if cal and cal.surprisal_model:
        model = cal.surprisal_model
        if no_model:
            console.print(f"[red]FAIL[/red] the calibration needs the language model {model}; drop --no-model")
            raise typer.Exit(1)
    elif cal and not no_model:
        no_model = True  # calibrated without the surprisal signal
    scorer = None
    if not no_model:
        try:
            with console.status(f"Loading {model} (first run downloads it)..."):
                scorer = HFScorer(model)
        except ScorerUnavailable as exc:
            console.print(f"[yellow]Surprisal skipped:[/yellow] {exc}")
    from .scan import segment_config_for

    cfg = segment_config_for(cal, grid_min_words, tables, include_section, exclude_section)
    with Progress(console=console) as bar:
        task = bar.add_task("Scoring windows", total=None)
        report = run_scan(
            manuscript,
            scorer=scorer,
            profile=StyleProfile.load(profile) if profile else None,
            model=cal,
            sensitivity=sensitivity,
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
    tm = m.get("tables") or {}
    if tm.get("windows"):
        console.print(
            f"Tables (untested): {tm['windows_scored']} table passages scored ({tm['words_scored']:,} words from short cells), "
            f"{tm['windows'] - tm['windows_scored']} too short to score."
            + (f" {tm['windows_flagged']} resemble AI text ({tm['words_flagged']:,} words); not counted below." if cal else "")
        )
    for note in report.trail["notes"]:
        console.print(f"[yellow]Note:[/yellow] {note}")
    if cal:
        c = report.meta["calibration"]
        console.print(
            f"Calibrated scan: {c['windows_flagged']} of {m['windows_scored']} windows resemble AI text "
            f"({c['words_flagged']:,} words) at the {sensitivity} setting (threshold {c['threshold']}). "
            "These are evidence to weigh, not verdicts."
        )
        if "warning" in c:
            console.print(f"[yellow]Warning:[/yellow] {c['warning']}")
        from .remediate import build_flags, build_uncertain, html_report, new_ledger, save_ledger, write_commented_copy

        parsed = load(manuscript)
        by_index = {b.index: b for b in parsed.blocks if b.part == "body"}
        flags = build_flags(report, parsed, sensitivity)
        if suggest_rewrites and flags:
            from .aigen import OllamaError, ollama_completer
            from .remediate import suggest_rewrite

            complete = ollama_completer(suggest_rewrites, timeout=900)
            try:
                with console.status("Drafting rewrites...") as status:
                    for n, f in enumerate(flags, 1):
                        status.update(f"Drafting rewrite {n} of {len(flags)} with {suggest_rewrites}...")
                        f["rewrite"] = suggest_rewrite(by_index[f["block_indexes"][0]].text, complete)
            except OllamaError as exc:
                console.print(f"[yellow]Rewrites skipped:[/yellow] {exc}")
        if second_reader and flags:
            from .remediate import second_read

            sent_words = sum(f["words"] for f in flags)
            console.print(
                f"[yellow]Second reader:[/yellow] this sends {len(flags)} flagged passage(s) ({sent_words:,} words) to Anthropic "
                f"({second_reader}). Unflagged text is not sent."
            )
            if not yes and not typer.confirm("Send them?", default=False):
                console.print("Second reader skipped; nothing was sent.")
            else:
                try:
                    from .aigen import anthropic_completer

                    complete = anthropic_completer(second_reader)
                    with console.status("Asking the second reader...") as status:
                        for n, f in enumerate(flags, 1):
                            status.update(f"Second reader: passage {n} of {len(flags)}...")
                            texts = [by_index[i].text for i in f["block_indexes"] if i in by_index]
                            got = second_read("\n".join(texts), texts[0], complete)
                            if got["why"]:
                                f["second_reader_why"] = got["why"]
                                f["second_reader"] = second_reader
                            if got["rewrite"]:
                                f["rewrite"] = got["rewrite"]
                                f["second_reader"] = second_reader
                except Exception as exc:  # noqa: BLE001  missing package, no key, network or API error
                    console.print(f"[yellow]Second reader skipped:[/yellow] {exc}. Comments use the built-in options only.")
        uncertain = build_uncertain(report, parsed)
        table_flags = build_flags(report, parsed, sensitivity, table=True)
        table_uncertain = build_uncertain(report, parsed, table=True)
        ledger = new_ledger(report, flags, sensitivity, uncertain, table_flags, table_uncertain)
        by_anchor = parsed.by_anchor()
        snippets = {f["id"]: " ".join(by_index[f["block_indexes"][0]].text.split())[:180] for f in flags + table_flags}
        snippets.update({u["id"]: " ".join(by_anchor[u["anchors"][0]].text.split())[:180] for u in uncertain + table_uncertain})
        save_ledger(ledger, out / f"{manuscript.stem}.ledger.json")
        page = html_report(report, ledger, snippets, out / f"{manuscript.stem}.report.html")
        console.print(f"Ledger: {out / (manuscript.stem + '.ledger.json')}   HTML report: {page}")
        if comments and (flags or table_flags):
            reviewed = out / f"{manuscript.stem}.reviewed.docx"
            res = write_commented_copy(manuscript, flags + table_flags, reviewed)
            console.print(
                f"[green]{len(flags) + len(table_flags)} comments added[/green]"
                + (f" ({len(table_flags)} on table text)" if table_flags else "")
                + f" to a copy: {reviewed}. Your manuscript is unchanged. "
                "Reply KEEP or AI-ASSISTED in a comment to settle it, edit the text, then run `provenance rescan`."
            )
            if res.skipped:
                console.print(f"[yellow]{len(res.skipped)} paragraphs could not carry a comment[/yellow] (for example inside text boxes).")
        elif not flags and not table_flags:
            console.print("No passages flagged at this setting.")
        if uncertain:
            console.print(f"{len(uncertain)} passages are not flagged but could not be called clearly human: see 'Worth a look' in the HTML report.")


@app.command()
def rescan(
    reviewed: Path,
    ledger: Optional[Path] = typer.Option(None, help="Ledger from the scan (default: reports/<name>.ledger.json)."),
    calibration: Optional[Path] = typer.Option(None, help="Calibration file (default: calibration/model.json)."),
    out: Path = typer.Option(Path("reports"), help="Folder with the ledger and report."),
    sensitivity: Optional[str] = typer.Option(None, help="strict, balanced or sensitive (default: the setting used for the scan)."),
) -> None:
    """Re-score edited paragraphs and read your KEEP / AI-ASSISTED replies. Only edited paragraphs are re-scored."""
    import time

    from .calibrate import CalibratedModel
    from .remediate import STATE_TEXT, html_report, ledger_counts, load_ledger, rescan_ledger, save_ledger
    from .scan import ScanReport
    from .signals.surprisal import HFScorer, ScorerUnavailable

    started = time.perf_counter()
    stem = reviewed.stem[: -len(".reviewed")] if reviewed.stem.endswith(".reviewed") else reviewed.stem
    ledger_path = ledger or out / f"{stem}.ledger.json"
    if not reviewed.is_file() or not ledger_path.is_file():
        console.print(f"[red]FAIL[/red] need the reviewed copy and its ledger ({ledger_path}); run `provenance scan` first")
        raise typer.Exit(1)
    check = check_docx(reviewed)
    if not check.ok:
        for problem in check.problems:
            console.print(f"[red]FAIL[/red] {problem}")
        raise typer.Exit(1)
    cal_path = calibration or Path("calibration/model.json")
    cal = CalibratedModel.load(cal_path) if cal_path.is_file() else None
    data = load_ledger(ledger_path)

    def scorer_factory():
        if cal and cal.surprisal_model:
            try:
                with console.status(f"Loading {cal.surprisal_model}..."):
                    return HFScorer(cal.surprisal_model)
            except ScorerUnavailable as exc:
                console.print(f"[red]FAIL[/red] {exc}")
                raise typer.Exit(1)
        return None

    snippets: dict = {}
    counts = rescan_ledger(reviewed, data, cal, scorer_factory, sensitivity=sensitivity, snippets=snippets)
    save_ledger(data, ledger_path)
    parsed = load(reviewed)
    by_anchor = parsed.by_anchor()
    unsure = data.get("uncertain", []) + data.get("table_uncertain", [])
    snippets.update({u["id"]: " ".join(by_anchor[u["anchors"][0]].text.split())[:180] for u in unsure if u["anchors"] and u["anchors"][0] in by_anchor})
    shell = ScanReport(
        meta=data.get("scan_meta") or {"file": data["manuscript"], "words_scored": 0, "words_total": 0, "windows_scored": 0},
        trail={}, sections=data.get("sections", []), excluded={}, excluded_tables=[],
    )
    page = html_report(shell, data, snippets, out / f"{stem}.report.html")
    t = Table("Status", "Passages")
    for k, v in sorted(ledger_counts(data).items()):
        t.add_row(STATE_TEXT.get(k, k), str(v))
    console.print(t)
    table_counts = ledger_counts(data, "table_flags")
    if table_counts:
        console.print("Table passages (untested): " + ", ".join(f"{v} {STATE_TEXT.get(k, k)}" for k, v in sorted(table_counts.items())))
    for f in data["flags"] + data.get("table_flags", []):
        if f["status"] == "removed":
            console.print(f"  {f['id']}: removed. {f['history'][-1].get('event', '')}")
    for d in counts.get("details", []):
        verdict = "below the threshold: resolved" if d["after"] < d["threshold"] else "still at or above the threshold"
        console.print(f"  {d['id']}: score {d['before']:.2f} -> {d['after']:.2f} over {d['paragraphs']} paragraph(s); threshold {d['threshold']}: {verdict}")
        if d.get("options"):
            console.print("    What still stands out in your new text:")
            for n, o in enumerate(d["options"], 1):
                console.print(f"    {n}. {o}")
    console.print(
        f"Re-scored {counts['rescored']} edited passages, {counts['unchanged']} unchanged, in {time.perf_counter() - started:.1f}s. "
        f"Ledger: {ledger_path}   HTML report: {page}"
    )


def _load_for_review(reviewed: Path, ledger: Optional[Path], out: Path):
    """Shared by check-ready and disclose: read the ledger and update it from the replies in the reviewed copy."""
    from .remediate import load_ledger, rescan_ledger, save_ledger

    stem = reviewed.stem[: -len(".reviewed")] if reviewed.stem.endswith(".reviewed") else reviewed.stem
    ledger_path = ledger or out / f"{stem}.ledger.json"
    if not reviewed.is_file() or not ledger_path.is_file():
        console.print(f"[red]FAIL[/red] need the reviewed copy and its ledger ({ledger_path}); run `provenance scan` first")
        raise typer.Exit(1)
    check = check_docx(reviewed)
    if not check.ok:
        for problem in check.problems:
            console.print(f"[red]FAIL[/red] {problem}")
        raise typer.Exit(1)
    data = load_ledger(ledger_path)
    counts = rescan_ledger(reviewed, data, None)  # reads KEEP / AI-ASSISTED replies; re-scoring is `rescan`'s job
    save_ledger(data, ledger_path)
    return stem, ledger_path, data, counts


@app.command()
def disclose(
    reviewed: Path,
    ledger: Optional[Path] = typer.Option(None, help="Ledger from the scan (default: reports/<name>.ledger.json)."),
    out: Path = typer.Option(Path("reports"), help="Folder for the disclosure file."),
    addin: bool = typer.Option(False, "--addin", help="Use the log the Word add-in kept for this document (give the .docx you reviewed in Word)."),
) -> None:
    """Write the disclosure statement and integrity report (Markdown) from your review."""
    from .remediate import disclosure_markdown, file_sha256, load_ledger, unresolved

    if addin:
        from .addin import install
        from .addin.ledger import ledgers_for

        if not reviewed.is_file():
            console.print(f"[red]FAIL[/red] {reviewed} not found")
            raise typer.Exit(1)
        found = [ledger] if ledger else ledgers_for(reviewed, install.ADDIN_HOME)
        if len(found) != 1:
            console.print(f"[red]FAIL[/red] no add-in log for {reviewed.name}; scan it in Word first" if not found
                          else f"[red]FAIL[/red] several add-in logs match {reviewed.name}; pick one with --ledger:\n" + "\n".join(f"  {p}" for p in found))
            raise typer.Exit(1)
        stem, data, counts = reviewed.stem, load_ledger(found[0]), {}
    else:
        stem, ledger_path, data, counts = _load_for_review(reviewed, ledger, out)
    text = disclosure_markdown(data, reviewed.name, file_sha256(reviewed), counts.get("edited_unscored", 0))
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{stem}.disclosure.md"
    target.write_text(text, encoding="utf-8")
    pending = len(unresolved(data))
    console.print(f"[green]Wrote[/green] {target}")
    if pending or counts.get("edited_unscored"):
        console.print(f"[yellow]Not ready:[/yellow] {pending} unresolved passage(s). The report says so at the top.")


@app.command("check-ready")
def check_ready(
    reviewed: Path,
    ledger: Optional[Path] = typer.Option(None, help="Ledger from the scan (default: reports/<name>.ledger.json)."),
    out: Path = typer.Option(Path("reports"), help="Folder with the ledger."),
) -> None:
    """Fail while any flag is unresolved or any edited flagged passage has not been re-scored."""
    from .remediate import OPEN_STATES, STATE_TEXT, unresolved

    stem, ledger_path, data, counts = _load_for_review(reviewed, ledger, out)
    pending = unresolved(data)
    edited = counts.get("edited_unscored", 0)
    waiting = sum(1 for f in data.get("table_flags", []) if f["status"] in OPEN_STATES)
    if waiting:
        console.print(f"Note: {waiting} untested table passage(s) are unanswered; they do not block.")
    if not pending and not edited:
        console.print(f"[green]READY[/green] {len(data['flags'])} flagged passage(s), all settled. Run `provenance disclose` for the statement.")
        return
    t = Table("ID", "Section", "Words", "Score", "Status")
    for f in pending:
        t.add_row(f["id"], (f["section"] or "")[:40], str(f["words"]), f"{f['probability']:.2f}", STATE_TEXT.get(f["status"], f["status"]))
    if pending:
        console.print(t)
    if edited:
        console.print(f"[yellow]{edited} edited passage(s) have not been re-scored.[/yellow] Run `provenance rescan` first.")
    console.print(f"[red]NOT READY[/red] {len(pending)} unresolved. Reply KEEP or AI-ASSISTED in each comment, or rewrite the passage and run `provenance rescan`.")
    raise typer.Exit(1)


# ---------------------------------------------------------------- Word add-in


def _need_addin_extra() -> None:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        console.print("[red]FAIL[/red] the add-in needs one more package: run `uv sync --extra ml --extra addin` (name both: uv removes extras you leave out).")
        raise typer.Exit(1)


@app.command("addin-install")
def addin_install(
    port: int = typer.Option(47811, help="Local port the add-in uses."),
    page: str = typer.Option("taskpane.html", help="Panel page to open (spike.html for the first test in Word)."),
) -> None:
    """Set up the Word add-in on this PC: a local certificate (Windows asks you to trust it once) and the add-in entry."""
    _need_addin_extra()
    from .addin.install import ADDIN_HOME, make_certificate, register_sideload, trust_certificate, write_manifest

    crt, _ = make_certificate(ADDIN_HOME)
    console.print(f"Certificate for localhost: {crt}")
    console.print("Windows will now ask whether to trust the 'Provenance add-in local CA'. Choose Yes so Word can open the panel.")
    if trust_certificate(ADDIN_HOME / "ca.crt"):
        console.print("[green]Trusted[/green] for your Windows account only.")
    else:
        console.print("[yellow]Not trusted[/yellow] (declined or failed). Run this command again to retry; the panel will not load until it is trusted.")
    manifest = write_manifest(ADDIN_HOME, port, page)
    register_sideload(manifest)
    console.print(f"Add-in registered for Word from {manifest}")
    console.print("Next: run `uv run provenance serve`, restart Word, then Home > AI text review.")


@app.command("addin-uninstall")
def addin_uninstall() -> None:
    """Remove the Word add-in entry and stop trusting its local certificate."""
    from .addin.install import untrust_certificate, unregister_sideload

    unregister_sideload()
    console.print("Add-in entry removed from Word.")
    console.print("Certificate trust removed." if untrust_certificate() else "Certificate was not in your trusted list (nothing to remove).")


@app.command("check-install")
def check_install() -> None:
    """Put a "Provenance check" icon on the desktop, for checking Markdown web pages before posting them."""
    _need_addin_extra()
    from .addin.install import ADDIN_HOME, create_check_shortcut, make_certificate, trust_certificate

    if not Path("calibration/model.json").is_file():
        console.print("[red]FAIL[/red] no calibration/model.json here: run this in the project folder that holds your calibration.")
        raise typer.Exit(1)
    make_certificate(ADDIN_HOME)
    if not trust_certificate(ADDIN_HOME / "ca.crt"):
        console.print("[yellow]Certificate not trusted[/yellow] (declined or failed): your browser will warn about the page.")
    if not create_check_shortcut(Path.cwd()):
        console.print("[red]FAIL[/red] Windows could not create the desktop icon.")
        raise typer.Exit(1)
    console.print("[green]Done[/green] \"Provenance check\" is on your desktop. Double-click it and choose a page, or drag a file onto it.")


@app.command("check-uninstall")
def check_uninstall() -> None:
    """Remove the "Provenance check" desktop icon."""
    from .addin.install import remove_check_shortcut

    console.print("Desktop icon removed." if remove_check_shortcut() else "[red]FAIL[/red] Windows could not remove the desktop icon.")


@app.command()
def serve(
    port: int = typer.Option(47811, help="Local port (must match addin-install)."),
    no_detector: bool = typer.Option(False, "--no-detector", help="Serve the panel files only (for the first test in Word)."),
) -> None:
    """Run the local service the Word add-in talks to. Leave it running while you use the panel; Ctrl+C stops it."""
    _need_addin_extra()
    from .addin import server as addin_server

    try:  # take the port first: finding it taken after a minute of loading would waste the wait
        srv = addin_server.make_server(port=port)
    except OSError:
        console.print(f"[red]FAIL[/red] The Provenance service is already running on port {port}, perhaps in another window. "
                      "Stop that copy (Ctrl+C in its window, or close the window) and try again.")
        raise typer.Exit(1)
    api = None
    if not no_detector:
        from .addin import api as addin_api
        from .signals.surprisal import ScorerUnavailable

        try:
            with console.status("Loading the detector..."):
                api = addin_api.build_default_api()
        except ScorerUnavailable as exc:
            console.print(f"[red]FAIL[/red] {exc}. Install both parts at once: `uv sync --extra ml --extra addin`.")
            srv.server_close()
            raise typer.Exit(1)
    srv.api = api
    if api is not None:  # Create rewrites for all: keep the PC awake, and say when it is over
        from .addin.notify import keep_awake, notify, run_end_message

        queue = api.queue
        queue.keep_awake = keep_awake
        queue.on_run_end = lambda state, done, total, doc: notify(*run_end_message(state, done, total, doc, queue.run_status()["reason"]))
    console.print(f"[green]Ready[/green] on https://localhost:{port} (this PC only). Open the add-in in Word. Ctrl+C to stop.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        console.print("Stopped.")
    finally:
        srv.server_close()


if __name__ == "__main__":
    app()
