"""Tabix indexes and barcodes of downloaded ATAC fragments files."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

from seqout.counts_io import _compression, _open


def _gzip_tools(path: Path, *tools: str) -> bool:
    """Whether the shell can stream ``path``: a gzip file, with the tools there."""
    return (
        os.name == "posix"
        and _compression(path) == "gz"
        and all(shutil.which(t) for t in ("gzip", *tools))
    )


def sorted_path(path: Path) -> Path:
    """Where the sorted, bgzipped copy of ``path`` goes."""
    return path.with_name(path.name.removesuffix(".gz") + ".sorted.gz")


def index_fragments(path: Path) -> Path:
    """
    Index a fragments file, sorting and recompressing it when tabix refuses it.

    tabix needs bgzip sorted by coordinate. A file that is neither (GSE184462
    ships plain gzip sorted by barcode) is copied to ``<name>.sorted.gz``.
    Returns the path of the indexed file. Needs pysam.
    """
    import pysam  # noqa: PLC0415

    copy = sorted_path(path)
    for p in (path, copy):
        if Path(f"{p}.tbi").exists():
            return p
    try:
        pysam.tabix_index(str(path), preset="bed", keep_original=True)
    except OSError:
        pass
    else:
        return path
    plain = copy.with_suffix("")
    try:
        _sort_fragments(path, plain)
        # compresses plain to copy, then removes plain
        pysam.tabix_index(str(plain), preset="bed", force=True)
    finally:
        plain.unlink(missing_ok=True)
    return copy


def _sort_fragments(src: Path, dest: Path) -> None:
    """Write ``src`` sorted by chromosome, then start, uncompressed."""
    if _gzip_tools(src, "sort"):
        # the pipe reports only the exit of sort, so a damaged file is caught here
        subprocess.run(["gzip", "-t", str(src)], check=True, capture_output=True)  # noqa: S603, S607
        # sort spills to disk beside the file, so the file need not fit in memory
        cmd = (
            f"gzip -dc {shlex.quote(str(src))} | LC_ALL=C sort -k1,1 -k2,2n "
            f"-T {shlex.quote(str(dest.parent))} > {shlex.quote(str(dest))}"
        )
        subprocess.run(cmd, shell=True, check=True)  # noqa: S602
        return
    _sort_in_memory(src, dest)


def _sort_in_memory(src: Path, dest: Path) -> None:
    """Sort ``src`` in memory: no ``sort`` on the PATH, or a file gzip cannot read."""
    with _open(src) as fh:
        rows = [line for line in fh if not line.startswith("#")]
    rows.sort(key=lambda line: (line.split("\t", 2)[0], int(line.split("\t", 2)[1])))
    with dest.open("w") as out:
        out.writelines(rows)


def fragment_barcodes(path: Path) -> list[str]:
    """List the distinct barcodes of a fragments file, in file order."""
    if _gzip_tools(path, "awk"):
        cmd = (
            f"gzip -dc {shlex.quote(str(path))} | "
            "awk -F'\\t' '!/^#/ && !seen[$4]++ { print $4 }'"
        )
        res = subprocess.run(  # noqa: S602
            cmd, shell=True, check=True, capture_output=True, text=True
        )
        return res.stdout.splitlines()
    with _open(path) as fh:
        return list(
            dict.fromkeys(
                line.split("\t", 4)[3] for line in fh if not line.startswith("#")
            )
        )
