"""
The seqout counts command: deposited counts as one AnnData or Seurat file.

The R package builds the Seurat object, because Python cannot write one.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from seqout.dataset import _GEO_PREFIXES
from seqout.helpers import part_path

_MANIFEST_COLUMNS = ("unit", "sample", "format", "has_metadata", "cached", "n_files")

# values go in argv, so none is pasted into R code
_SEURAT_R = """
a <- commandArgs(TRUE)
sample <- if (length(a) > 3) a[-(1:3)] else NULL
args <- list(a[1], sample = sample, sample_metadata = TRUE)
# older seqout lacks gene_names
if ("gene_names" %in% names(formals(seqout::Seqout2Seurat))) {
  args$gene_names <- (a[3] == "TRUE")
}
saveRDS(do.call(seqout::Seqout2Seurat, args), a[2])
"""


def add_parser(sub: Any) -> None:
    """Register the counts subcommand."""
    p = sub.add_parser(
        "counts",
        help=(
            "write the counts and metadata of a study as AnnData (.h5ad) "
            "or Seurat (.rds)"
        ),
        description=(
            "Read the counts files of a GEO, ArrayExpress or GEA accession into one "
            "object. The sample metadata and the per-cell metadata are joined to "
            "it. Without -o, the command lists the readable units and downloads "
            "nothing."
        ),
    )
    p.add_argument(
        "accession",
        help="GSE, GSM, E-MTAB-* or E-GEAD-* accession, or an accession linked to one",
    )
    p.add_argument(
        "-o",
        "--saveto",
        "--save-to",
        dest="save_to",
        type=Path,
        metavar="FILE",
        help="write AnnData to FILE.h5ad, or a Seurat object to FILE.rds (needs R)",
    )
    p.add_argument(
        "-s",
        "--sample",
        dest="samples",
        action="append",
        metavar="GSM",
        help="read only this sample or unit. Repeat it for more (default: all)",
    )
    p.add_argument(
        "--gene-names",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "name the features by gene name from the files (default: enabled; "
            "pass --no-gene-names to keep original identifiers)"
        ),
    )
    p.add_argument(
        "--cache-dir",
        type=Path,
        metavar="DIR",
        help="the directory for downloads (default: ~/.cache/seqout/counts)",
    )


def cmd_counts(args: argparse.Namespace) -> None:
    """Run seqout counts."""
    out: Path | None = args.save_to
    if out is not None and out.suffix.lower() not in {".h5ad", ".rds"}:
        msg = f"{out}: the output must end in .h5ad (AnnData) or .rds (Seurat)"
        raise SystemExit(msg)
    args.accession = _counts_accession(args.accession.strip())
    if out is not None and out.suffix.lower() == ".rds":
        _write_seurat(args, out)
    else:
        _read_counts(args, out)
    if out is not None:
        Console().print(f"[green]✓[/] wrote [bold]{out}[/]")


def _counts_accession(accession: str) -> str:
    """Give the GEO or ArrayExpress record of an accession that has no counts."""
    if accession.upper().startswith((*_GEO_PREFIXES, "GSM")):
        return accession
    from seqout.seqout import connect_to_seqout  # noqa: PLC0415

    try:
        with connect_to_seqout(backend="api") as sq:
            linked = sq.get(accession).geo
    except Exception:
        return accession
    if not linked:
        return accession
    Console(stderr=True).print(f"[dim]{accession} is {linked} in GEO.[/]")
    return linked


def _read_counts(args: argparse.Namespace, out: Path | None) -> None:
    """List the units, or with out read them into one AnnData file."""
    from seqout.counts import SeqoutCounts  # noqa: PLC0415

    try:
        counts = SeqoutCounts(args.accession, cache_dir=args.cache_dir)
        if out is None:
            _print_manifest(counts.manifest())
            return
        adata = counts.anndata(sample=args.samples, gene_names=args.gene_names)
        # a failed write must not leave half a file under the wanted name
        part = part_path(out)
        adata.write_h5ad(part)
        part.replace(out)
    except ImportError as e:
        msg = f'{e}. Install the readers: pip install "seqout[counts]"'
        raise SystemExit(msg) from e
    except ValueError as e:
        raise SystemExit(str(e)) from e
    Console().print(f"{adata.n_obs} cells x {adata.n_vars} features")


def _print_manifest(manifest: Any) -> None:
    table = Table(header_style="bold green")
    for col in _MANIFEST_COLUMNS:
        table.add_column(col)
    for row in manifest.to_dict("records"):
        table.add_row(*(str(row[c]) for c in _MANIFEST_COLUMNS))
    console = Console()
    console.print(table)
    console.print("[dim]Add -o FILE.h5ad or -o FILE.rds to read these units.[/]")


def _write_seurat(args: argparse.Namespace, out: Path) -> None:
    rscript = shutil.which("Rscript")
    if rscript is None:
        msg = (
            "A Seurat object needs R with the seqout and SeuratObject packages. "
            "Rscript is not on the PATH; write -o FILE.h5ad instead."
        )
        raise SystemExit(msg)
    names = "TRUE" if args.gene_names else "FALSE"
    argv = [args.accession, str(out), names, *(args.samples or [])]
    done = subprocess.run([rscript, "-e", _SEURAT_R, *argv], check=False)  # noqa: S603
    if done.returncode:
        raise SystemExit(done.returncode)
