"""
The table commands of one accession: metadata, enrichment and others.

One implementation serves them all; a command is a row source.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.table import Table

from seqout.cli.save import FORMATS, _flat, save_rows
from seqout.dataset import dump_records, flatten_records, join_samples
from seqout.seqout import connect_to_seqout

if TYPE_CHECKING:
    import argparse
    from collections.abc import Callable

    from seqout.dataset import Dataset

_MAX_COLUMNS = 8

# a joined table shows the submitted columns first, then these
_SUBMITTED_SHOWN = 5
_ADDED_SHOWN = (
    "enriched.tissue",
    "enriched.disease",
    "enriched.assay",
    "pentimento.cells",
    "pentimento.sex_verdict",
    "pentimento.species_called",
)
_ADDED = ("enriched.", "pentimento.")


def _fastq_rows(ds: Dataset) -> list[dict[str, Any]]:
    return [f.model_dump(mode="json") for f in ds.fastqs]


# name: (help, noun, rows of a Dataset)
TABLES: dict[str, tuple[str, str, Callable[[Dataset], list[dict[str, Any]]]]] = {
    "metadata": (
        "show the submitted sample metadata. --enriched and --pentimento add columns",
        "sample",
        lambda ds: dump_records(ds.samples),
    ),
    "enrichment": (
        "show the LLM-enriched sample metadata (tissue, disease, cell type, ...)",
        "enriched sample",
        lambda ds: dump_records(ds.enriched),
    ),
    "pentimento": (
        "show the read-derived calls of each sample (cells, sex, species, microbes)",
        "screened sample",
        lambda ds: dump_records(ds.single_cell),
    ),
    "fastqs": (
        "list or download the FASTQ files of a study",
        "FASTQ file",
        _fastq_rows,
    ),
}


def add_parsers(sub: Any) -> None:
    """Register one subcommand for each entry of TABLES."""
    for name, (text, _, _) in TABLES.items():
        # capitalize() makes "FASTQ" lower case
        sentence = text[0].upper() + text[1:] + "."
        p = sub.add_parser(name, help=text, description=sentence)
        p.add_argument(
            "accession",
            help="a study accession, or the accession of one of its samples or runs",
        )
        # only fastqs has --out; only metadata joins other sources
        p.set_defaults(out=None, with_enriched=False, with_pentimento=False)
        # --saveto is the spelling of the older commands
        save_flags = ["--save-to", "--saveto"]
        if name != "fastqs":
            save_flags.insert(0, "-o")
        p.add_argument(
            *save_flags,
            dest="save_to",
            type=Path,
            metavar="FILE",
            help=f"write every row and column to FILE ({FORMATS})",
        )
        p.add_argument(
            "-m",
            "--max",
            dest="max_rows",
            type=int,
            default=20,
            metavar="N",
            help="rows to print (default: 20). A saved file gets every row",
        )
        if name == "metadata":
            p.add_argument(
                "--enriched",
                "--enrichment",
                dest="with_enriched",
                action="store_true",
                help="add the LLM-enriched fields of each sample",
            )
            p.add_argument(
                "--pentimento",
                dest="with_pentimento",
                action="store_true",
                help="add the read-derived calls of each sample",
            )
        if name == "fastqs":
            # as in seqout bams: -o is where the files go
            p.add_argument(
                "-o",
                "--out",
                type=Path,
                metavar="DIR",
                help="download the files into DIR (default: list the files)",
            )


def _cell(value: Any) -> str:
    if value in (None, [], ""):
        return "—"
    return str(_flat(value))


def _table(
    title: str, rows: list[dict[str, Any]], max_rows: int, *, joined: bool = False
) -> Table:
    """Show the columns that tell the rows apart first, and no empty column."""
    values = {c: [_cell(r.get(c)) for r in rows] for c in rows[0]}
    filled = [c for c, v in values.items() if set(v) != {"—"}]
    # sorted() is stable: the first column and the source order are kept
    shown = sorted(filled, key=lambda c: c != filled[0] and len(set(values[c])) == 1)
    if joined:
        submitted = [c for c in shown if not c.startswith(_ADDED)]
        shown = submitted[:_SUBMITTED_SHOWN] + [c for c in _ADDED_SHOWN if c in filled]
    else:
        shown = shown[:_MAX_COLUMNS]
    table = Table(title=title, title_style="bold", header_style="bold green")
    short = [c.rsplit(".", 1)[-1] for c in shown]
    for col, name in zip(shown, short, strict=True):
        # two sources of a joined table can share a field name
        table.add_column(col if short.count(name) > 1 else name, overflow="fold")
    for i in range(min(len(rows), max_rows)):
        table.add_row(*(values[c][i] for c in shown))
    return table


def cmd_table(args: argparse.Namespace) -> None:
    """Run seqout metadata, enrichment, pentimento or fastqs."""
    # a download reads the run list itself: list first only to save the list
    if args.out is None or args.save_to is not None:
        show_table(
            args.command,
            args.accession,
            save_to=args.save_to,
            max_rows=args.max_rows,
            with_enriched=args.with_enriched,
            with_pentimento=args.with_pentimento,
        )
    if args.out is not None:
        from seqout.cli.cli import cmd_download_runs  # noqa: PLC0415

        cmd_download_runs(args.accession.strip(), str(args.out), "fastq")


def show_table(
    command: str,
    accession: str,
    *,
    save_to: Path | None = None,
    max_rows: int = 20,
    with_enriched: bool = False,
    with_pentimento: bool = False,
) -> None:
    """Print or save one table of TABLES."""
    acc = accession.strip()
    console, err = Console(), Console(stderr=True)
    _, noun, source = TABLES[command]
    joined = with_enriched or with_pentimento
    try:
        with (
            connect_to_seqout(backend="api") as sq,
            err.status(f"[bold]Reading {acc}…[/]"),
        ):
            ds = sq.get(acc)
            if joined:
                # joined columns carry the prefix of their source, and are flat
                rows = join_samples(
                    ds, enriched=with_enriched, pentimento=with_pentimento
                ).to_dict("records")
            else:
                rows = source(ds)
    except Exception as e:
        err.print(f"[red]Failed:[/] {e}")
        raise SystemExit(1) from e
    if not rows:
        err.print(f"[yellow]{acc} has no {noun}s.[/]")
        raise SystemExit(1)

    # JSON keeps the nesting; a table format gets one column per field
    as_json = save_to is not None and save_to.suffix.lower() == ".json"
    flat = rows if joined or as_json else flatten_records(rows)
    if save_to is not None:
        save_rows(flat, save_to)
        err.print(f"[green]Wrote {len(rows)} row(s) to[/] {save_to}")
    elif not sys.stdout.isatty():
        save_rows(flat, None)
    else:
        title = f"{acc} — {len(rows)} {noun}(s)"
        console.print(_table(title, flat, max_rows, joined=joined))
        if len(flat[0]) > _MAX_COLUMNS or len(rows) > max_rows:
            console.print(
                f"[dim]Showing {min(len(rows), max_rows)} of {len(rows)} row(s); "
                "--save-to FILE writes every row and column.[/]"
            )
