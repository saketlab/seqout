"""Compressed-file IO and per-cell annotation tables shared by the readers."""

from __future__ import annotations

import bz2
import csv
import logging
import lzma
import re
import shutil
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

_META_FIELD_HINTS: dict[str, tuple[str, ...]] = {
    "subject": (
        "subject",
        "individual",
        "patient",
        "participant",
        "donor",
        "orig.ident",
        "mouse",
        "animal",
    ),
    "sample_id": (
        "sample",
        "sample_id",
        "sampleid",
        "biosample",
        "specimen",
        "aliquot",
        "gsm",
    ),
    "celltype": (
        "celltype",
        "cell_type",
        "cell.type",
        "cell_class",
        "annotation",
        "annot",
        "subtype",
        "cell_subtype",
        "cell_label",
        "majortype",
        "major_type",
        "minortype",
        "minor_type",
        "lineage",
        "population",
        "cell_ontology",
    ),
    "cluster": (
        "cluster",
        "seurat_clusters",
        "leiden",
        "louvain",
        "ident",
        "subcluster",
        "resolution",
    ),
    "tissue": ("tissue", "organ", "region", "site", "compartment", "source_name"),
    "condition": ("condition", "treatment", "disease", "status", "group", "genotype"),
    "sex": ("sex", "gender"),
    "age": ("age", "age_years", "development_stage", "timepoint", "time_point"),
}


try:
    # ISA-L is a speed-only optional dependency with platform-limited wheels
    from isal import igzip as _gzip
    from isal import isal_zlib as _zlib
except ImportError:  # pragma: no cover
    import gzip as _gzip
    import zlib as _zlib

InflateError = _zlib.error


def _compression(path: Path) -> str | None:
    """Sniff gzip, bzip2 or xz magic bytes, regardless of file suffix."""
    with path.open("rb") as f:
        magic = f.read(6)
    if magic.startswith(b"\x1f\x8b"):
        return "gz"
    if magic.startswith(b"BZh"):
        return "bz2"
    if magic.startswith(b"\xfd7zXZ\x00"):
        return "xz"
    return None


def _open(path: Path, mode: str = "rt") -> Any:
    """Open a possibly-compressed (gzip, bzip2, xz) file transparently."""
    # text mode reads UTF-8 on every OS. Windows defaults to cp1252.
    encoding = None if "b" in mode else "utf-8"
    kind = _compression(path)
    if kind == "gz":
        return _gzip.open(path, mode, encoding=encoding)
    if kind == "bz2":
        return bz2.open(path, mode, encoding=encoding)
    if kind == "xz":
        return lzma.open(path, mode, encoding=encoding)
    return path.open(mode, encoding=encoding)


_SNIFF_BYTES = 8192


def _sniff_delim(head: str) -> str:
    return max(("\t", ",", ";", " "), key=head.count)


def _text(path: Path) -> str:
    """Whole file as text."""
    with _open(path, "rb") as f:
        return f.read().decode("utf-8", errors="replace")


def _read_rows(path: Path) -> list[list[str]]:
    text = _text(path)
    delim = _sniff_delim(text[:_SNIFF_BYTES])
    return [row for row in csv.reader(text.splitlines(), delimiter=delim) if row]


def _first_column(path: Path) -> list[str]:
    return [row[0] for row in _read_rows(path)]


_ARCHIVE_EXTS = frozenset({".gz", ".bgz", ".bz2", ".xz"})


def _gunzip_beside(path: Path) -> Path:
    """
    Decompress to a sibling without the compression suffix, or reuse it if present.

    Peels stacked layers (such as an .rds or .RData gzipped by saveRDS/save and
    gzipped a second time by GEO) until the uncompressed stream is reached.
    """
    current = path
    for _ in range(3):
        if _compression(current) is None:
            return current
        # saveRDS() gzips without a .gz suffix, so x.rds and x.rda both become x
        plain = (
            current.with_suffix("")
            if current.suffix.lower() in _ARCHIVE_EXTS
            else current.with_name(current.name + ".plain")
        )
        if not plain.exists():
            # write to scratch and rename. An interrupted copy must not look complete
            tmp = plain.with_name(plain.name + ".part")
            with _open(current, "rb") as src, tmp.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            tmp.replace(plain)
        current = plain
    return current


def _match_field(col: str, hints: tuple[str, ...]) -> bool:
    """Token-aware hint match: age matches age_years, not percentage."""
    low = col.lower()
    tokens = set(re.split(r"[^a-z0-9]+", low))
    for h in hints:
        if h in tokens:
            return True
        if ("_" in h or "." in h or len(h) >= 8) and h in low:  # noqa: PLR2004
            return True
    return False


def describe_metadata(columns: list[str]) -> dict[str, list[str]]:
    """
    Annotation categories covered by a metadata table, mapped to source columns.

    Source columns distinguish disease_status from treatment.
    """
    out: dict[str, list[str]] = {}
    for category, hints in _META_FIELD_HINTS.items():
        matched = [c for c in columns if _match_field(c, hints)]
        if matched:
            out[category] = matched
    return out


def read_metadata(path: Path) -> pd.DataFrame:
    """Read a per-cell annotation table, keyed by first column."""
    with _open(path, "rb") as fh:
        delim = _sniff_delim(fh.read(_SNIFF_BYTES).decode("utf-8", errors="replace"))
    # round_trip: pandas' default float parser is off by up to 1 ULP
    with _open(path, "rb") as fh:
        frame = pd.read_csv(
            fh,
            sep=delim,
            index_col=0,
            float_precision="round_trip",
            encoding_errors="replace",
        )
    frame.index = frame.index.astype(str)
    return frame
