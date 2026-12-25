"""Data model and grouping rules for SeqoutListCounts."""

from __future__ import annotations

import contextlib
import importlib
import json
import logging
import re
import struct
import zlib
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Literal

import numpy as np
import pandas as pd

from seqout.counts_names import (
    _COMPRESSION_SUFFIX,
    _EMBEDDED_METADATA_FORMATS,
    Role,
    _has_triplet_tails,
    _named_triplet,
    _require,
    bare_name,
    group_key,
    is_filtered,
    is_image_archive,
    is_loose_annotation,
    is_normalised,
    is_spatial_asset,
    modality_in,
    modality_rank,
    spatial_asset_name,
    spatial_bin_rank,
    spatial_bin_tag,
)
from seqout.helpers import hdf5_stored_eof

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

logger = logging.getLogger(__name__)

# values between the bulk and single-cell cutoffs stay unknown
_BULK_MAX_OBS = 32
_SC_MIN_OBS = 400

# a cell barcode, with the GEM well CellRanger appends
_BARCODE_RE = re.compile(r"^[ACGTN]{12,}(-\d+)?$")
_LABELS_SAMPLED = 200


def mostly(labels: pd.Index, pattern: re.Pattern[str]) -> bool:
    """Whether most of the leading labels match a pattern."""
    head = [str(v) for v in labels[:_LABELS_SAMPLED]]
    return sum(bool(pattern.match(v)) for v in head) > len(head) / 2


def mostly_barcodes(labels: pd.Index) -> bool:
    """Whether most of the leading labels are cell barcodes."""
    return mostly(labels, _BARCODE_RE)


Kind = Literal["single_cell", "bulk", "unknown"]

_DIGITS = re.compile(r"[0-9]+")
_BRACKETED = r"\[([^\]]+)\]\s*$"
_ENTITY_PREFIX_RE = re.compile(
    r"^(?:patient|subject|donor|sample|specimen|individual|case)[\s_:-]+",
    re.IGNORECASE,
)


def _gsm_key(value: object) -> str | None:
    if value is None or pd.isna(value):
        return None
    text = str(value).strip().lower()
    # GEO strips leading zeros: header 0869, record 869
    if _DIGITS.fullmatch(text):
        return text.lstrip("0") or "0"
    return text


def match_gsm(columns: list[str], fields: pd.DataFrame) -> list[str] | None:
    """
    Map series-level column names to GSMs, or None without a one-to-one match.

    fields holds title, description and characteristics, indexed by GSM, in
    the order to try them.
    """
    if len(columns) > len(fields.index):
        return None
    want = [_gsm_key(c) for c in columns]
    for name in fields.columns:
        forms = [fields[name]]
        if name == "title":
            # a title can end in the submitter's own id in brackets (GSE178341)
            forms.append(fields[name].astype("string").str.extract(_BRACKETED)[0])
        # GEO writes "patient HN1", "donor P1"
        stripped = (
            fields[name].astype("string").str.replace(_ENTITY_PREFIX_RE, "", regex=True)
        )
        if not stripped.equals(fields[name].astype("string")):
            forms.append(stripped)
        for values in forms:
            seen: dict[str, list[str]] = {}
            for gsm, value in zip(fields.index, values, strict=True):
                if (key := _gsm_key(value)) is not None:
                    seen.setdefault(key, []).append(str(gsm))
            hits = [seen.get(k, []) for k in want]
            if all(len(h) == 1 for h in hits) and len({h[0] for h in hits}) == len(
                hits
            ):
                return [h[0] for h in hits]
    return None


@dataclass(frozen=True)
class SuppFile:
    """One supplementary file, before download."""

    url: str
    role: Role
    sample: str | None = None
    platform: str | None = None
    member: str | None = None

    @property
    def name(self) -> str:
        """The file's basename, or its path inside the tar it came from."""
        return self.member or self.url.rsplit("/", 1)[-1]


@dataclass
class Unit:
    """A group of files that read as one matrix."""

    label: str
    fmt: Literal[
        "10x_mtx",
        "10x_h5",
        "h5ad",
        "h5mu",
        "loom",
        "rds",
        "rcc",
        "dcc",
        "table",
        "tar",
    ]
    files: list[SuppFile]
    sample: str | None = None
    platform: str | None = None
    preferred: bool = True
    metadata_files: list[SuppFile] = field(default_factory=list)
    # SpaceRanger positions, scale factors and image. Fetched on read, not by raw()
    spatial_files: list[SuppFile] = field(default_factory=list)
    member_id: str | None = None
    tar_archive: str | None = None

    @property
    def urls(self) -> list[str]:
        """Every URL this unit needs, matrix files and annotation alike."""
        return sorted(
            {f.url for f in self.files} | {f.url for f in self.metadata_files}
        )

    @property
    def spatial_bin(self) -> str | None:
        """The Visium HD bin the unit's files name, such as "008um"."""
        return spatial_bin_tag(" ".join(f.name for f in self.files))

    @property
    def has_metadata(self) -> bool:
        """Whether per-cell annotation is available, sidecar or embedded."""
        return bool(self.metadata_files) or self.fmt in _EMBEDDED_METADATA_FORMATS


@dataclass
class CountMatrix:
    """
    Counts matrix with observations in rows.

    Observations are cells for single-cell data and biological samples for bulk.
    """

    X: Any
    obs: pd.DataFrame
    var: pd.DataFrame
    kind: Kind
    fmt: str
    accession: str | None = None
    source: str = ""
    evidence: list[str] = field(default_factory=list)
    metadata_fields: dict[str, list[str]] = field(default_factory=dict)
    spatial_dir: Path | None = None
    spatial_coords: np.ndarray | None = None
    spatial_uns: dict[str, Any] | None = None
    member_id: str | None = None
    sidecar_joins: list[dict[str, Any]] = field(default_factory=list)
    gene_name_failed: bool = False
    combine_report: dict[str, Any] | None = None
    gene_provenance: dict[str, Any] | None = None

    @property
    def has_metadata(self) -> bool:
        """Whether obs contains per-observation annotation."""
        return not self.obs.empty and self.obs.shape[1] > 0

    @property
    def shape(self) -> tuple[int, int]:
        """Observations by features, in the orientation of X."""
        return (self.obs.shape[0], self.var.shape[0])

    @property
    def cellxgene(self) -> Any:
        """Observations by features, as stored (CSR)."""
        return self.X

    @property
    def genexcell(self) -> Any:
        """Features by observations. CSR transposes to CSC."""
        return self.X.T

    def __repr__(self) -> str:
        n_obs, n_var = self.shape
        label = "cells" if self.kind == "single_cell" else "obs"
        return (
            f"CountMatrix({self.accession or '?'}, {self.kind}, {self.fmt}, "
            f"{n_obs} {label} x {n_var} genes)"
        )

    @property
    def summary(self) -> pd.Series:
        """What was read and how it was classified, as one printable record."""
        n_obs, n_var = self.shape
        return pd.Series(
            {
                "accession": self.accession,
                "kind": self.kind,
                "format": self.fmt,
                "observations": n_obs,
                "features": n_var,
                "sparse": hasattr(self.X, "nnz"),
                "obs_columns": self.obs.shape[1],
                "metadata_fields": ", ".join(self.metadata_fields) or "none",
                "evidence": "; ".join(self.evidence),
                "source": self.source,
            },
            name=self.accession or "matrix",
        )

    def to_anndata(self) -> Any:
        """Wrap as AnnData in observations-by-features orientation."""
        ad = _require("anndata")
        a = ad.AnnData(X=self.X, obs=self.obs, var=self.var)
        coord_pair = detect_spatial_coords(self.obs)
        if self.spatial_coords is not None and len(self.spatial_coords) == len(
            self.obs
        ):
            a.obsm["spatial"] = np.asarray(self.spatial_coords, dtype=float)
        elif coord_pair is not None:
            coords = self.obs[list(coord_pair)].apply(pd.to_numeric, errors="coerce")
            a.obsm["spatial"] = coords.to_numpy(dtype=float)
        lib_id = self.accession or "slice1"
        if self.spatial_dir is not None:
            spatial_uns = _load_spatial_uns(self.spatial_dir, lib_id)
            if spatial_uns is not None:
                a.uns["spatial"] = {lib_id: spatial_uns}
        if "spatial" not in a.uns and self.spatial_uns:
            a.uns["spatial"] = dict(self.spatial_uns)
        if "spatial" not in a.uns and "spatial" in a.obsm:
            meta: dict[str, Any] = {"library_id": lib_id}
            if coord_pair is not None:
                meta["coord_columns"] = list(coord_pair)
            a.uns["spatial"] = {
                lib_id: {"images": {}, "scalefactors": {}, "metadata": meta}
            }
        a.uns["seqout"] = self.provenance()
        if self.combine_report is not None:
            a.uns["seqout_combine_report"] = self.combine_report
        if self.gene_provenance is not None:
            a.uns["seqout_gene_provenance"] = self.gene_provenance
        else:
            from seqout.counts_audit import init_gene_provenance  # noqa: PLC0415

            lbl = self.member_id or self.accession or "unit1"
            a.uns["seqout_gene_provenance"] = init_gene_provenance([self], [lbl])
        return a

    def to_count_data(
        self,
        *,
        min_counts: int | None = None,
        integer: bool = False,
        round_counts: bool = False,
        genes_by_samples: bool = False,
    ) -> CountData:
        """Convert this CountMatrix to aligned counts and metadata DataFrames."""
        from seqout.counts import to_count_data  # noqa: PLC0415

        return to_count_data(
            self,
            min_counts=min_counts,
            integer=integer,
            round_counts=round_counts,
            genes_by_samples=genes_by_samples,
        )

    def to_deseq2(
        self,
        *,
        design: str = "~1",
        min_counts: int | None = None,
        round_counts: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Convert this CountMatrix to a PyDESeq2 ``DeseqDataSet``."""
        from seqout.counts import to_deseq2  # noqa: PLC0415

        return to_deseq2(
            self,
            design=design,
            min_counts=min_counts,
            round_counts=round_counts,
            **kwargs,
        )

    def to_edger(
        self,
        *,
        group: str | Sequence[Any] | None = None,
        min_counts: int | None = None,
        round_counts: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Convert this CountMatrix to an edgePython ``DGEList``."""
        from seqout.counts import to_edger  # noqa: PLC0415

        return to_edger(
            self,
            group=group,
            min_counts=min_counts,
            round_counts=round_counts,
            **kwargs,
        )

    def provenance(self) -> dict[str, Any]:
        """Return what `uns["seqout"]` records about where the matrix came from."""
        out: dict[str, Any] = {
            "accession": self.accession,
            "kind": self.kind,
            "format": self.fmt,
            "source": self.source,
            "evidence": self.evidence,
            "has_metadata": self.has_metadata,
            "metadata_fields": self.metadata_fields,
        }
        if self.sidecar_joins:
            out["sidecar_joins"] = list(self.sidecar_joins)
        return out

    def to_dataframe(
        self, orientation: Literal["genes_by_obs", "obs_by_genes"] = "genes_by_obs"
    ) -> pd.DataFrame:
        """Dense DataFrame. genes_by_obs is the conventional bulk layout."""
        x = self.X.toarray() if hasattr(self.X, "toarray") else self.X
        df = pd.DataFrame(x, index=self.obs.index, columns=self.var.index)
        return df.T if orientation == "genes_by_obs" else df


@dataclass
class CountData:
    """
    Aligned counts matrix and sample/feature metadata DataFrames.

    Returned by `SeqoutCounts.count_data()`, `CountMatrix.to_count_data()`,
    and `to_count_data()`.
    """

    counts: pd.DataFrame
    metadata: pd.DataFrame
    features: pd.DataFrame
    kind: Kind = "unknown"
    gene_provenance: dict[str, Any] | None = None
    combine_report: dict[str, Any] | None = None

    def __repr__(self) -> str:
        n_r, n_c = self.counts.shape
        return (
            f"CountData({self.kind}, counts={n_r}x{n_c}, "
            f"metadata={self.metadata.shape[1]} cols, "
            f"features={self.features.shape[1]} cols)"
        )

    def to_deseq2(
        self,
        *,
        design: str = "~1",
        min_counts: int | None = None,
        round_counts: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Convert this CountData to a PyDESeq2 ``DeseqDataSet``."""
        from seqout.counts import to_deseq2  # noqa: PLC0415

        return to_deseq2(
            self,
            design=design,
            min_counts=min_counts,
            round_counts=round_counts,
            **kwargs,
        )

    def to_edger(
        self,
        *,
        group: str | Sequence[Any] | None = None,
        min_counts: int | None = None,
        round_counts: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Convert this CountData to an edgePython ``DGEList``."""
        from seqout.counts import to_edger  # noqa: PLC0415

        return to_edger(
            self,
            group=group,
            min_counts=min_counts,
            round_counts=round_counts,
            **kwargs,
        )


_SPATIAL_COORD_PAIRS = (
    # 10x SpaceRanger Visium / Visium HD ([x, y] = [col, row])
    ("pxl_col_in_fullres", "pxl_row_in_fullres"),
    # 10x Xenium
    ("x_centroid", "y_centroid"),
    ("centroid_x", "centroid_y"),
    # NanoString CosMx SMI (slide-global ahead of local FOV pixels)
    ("centerx_global_px", "centery_global_px"),
    ("centerx_local_px", "centery_local_px"),
    # Vizgen MERSCOPE / MERFISH
    ("center_x", "center_y"),
    # Slide-seq / Slide-seqV2 / Curio Seeker
    ("xcoord", "ycoord"),
    ("x_um", "y_um"),
    ("x_location", "y_location"),
    # NanoString GeoMx DSP
    ("roicoordinatex", "roicoordinatey"),
    ("roi.coordinate.x", "roi.coordinate.y"),
    ("roi_coordinate_x", "roi_coordinate_y"),
    # Stereo-seq / DBiT-seq / SpatialExperiment / Giotto / generic
    ("spatial_x", "spatial_y"),
    ("sdimx", "sdimy"),
    ("imagecol", "imagerow"),
    ("x", "y"),
)


def detect_spatial_coords(obs: pd.DataFrame) -> tuple[str, str] | None:
    """Return the `(x_col, y_col)` spatial coordinate columns in `obs`, or None."""
    if obs.empty or obs.shape[1] < 2:  # noqa: PLR2004
        return None
    by_low: dict[str, str] = {}
    for c in obs.columns:
        by_low.setdefault(str(c).strip().lower(), str(c))
    for x_low, y_low in _SPATIAL_COORD_PAIRS:
        if x_low not in by_low or y_low not in by_low:
            continue
        x_col, y_col = by_low[x_low], by_low[y_low]
        s_x, s_y = obs[x_col], obs[y_col]
        if s_x.dtype.kind == "b" or s_y.dtype.kind == "b":
            continue
        nx = pd.to_numeric(s_x, errors="coerce")
        ny = pd.to_numeric(s_y, errors="coerce")
        valid = np.isfinite(nx.to_numpy(dtype=float)) & np.isfinite(
            ny.to_numpy(dtype=float)
        )
        if int(valid.sum()) >= 1:
            return x_col, y_col
    return None


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


def _read_png_array(path: Path) -> np.ndarray | None:  # noqa: PLR0911
    """Load a PNG image via Pillow, Matplotlib, or an 8-bit stdlib fallback."""
    for mod_name in ("PIL.Image", "matplotlib.image"):
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        try:
            if mod_name == "PIL.Image":
                with mod.open(path) as im:
                    return np.asarray(im)
            return np.asarray(mod.imread(path))
        except Exception as exc:
            logger.debug("could not decode %s with %s: %s", path.name, mod_name, exc)

    try:
        data = path.read_bytes()
    except OSError:
        return None
    if not data.startswith(_PNG_SIGNATURE):
        return None
    pos = len(_PNG_SIGNATURE)
    width = height = bpp = 0
    idat = bytearray()
    while pos + 8 <= len(data):
        length, ctype = struct.unpack_from(">I4s", data, pos)
        pos += 8
        chunk = data[pos : pos + length]
        pos += length + 4
        if ctype == b"IHDR":
            w, h, depth, col_type, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", chunk[:13]
            )
            if depth != 8 or comp != 0 or filt != 0 or interlace != 0:  # noqa: PLR2004
                return None
            if col_type not in _PNG_CHANNELS:
                return None
            width, height, bpp = w, h, _PNG_CHANNELS[col_type]
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if width <= 0 or height <= 0 or not idat:
        return None
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    stride = width * bpp
    if len(raw) < height * (1 + stride):
        return None
    out = bytearray(height * stride)
    prev = bytearray(stride)
    for row in range(height):
        off = row * (1 + stride)
        ftype = raw[off]
        line = raw[off + 1 : off + 1 + stride]
        cur = bytearray(stride)
        if ftype == 0:
            cur[:] = line
        elif ftype == 1:
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (line[i] + left) & 0xFF
        elif ftype == 2:  # noqa: PLR2004
            for i in range(stride):
                cur[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:  # noqa: PLR2004
            for i in range(stride):
                left = cur[i - bpp] if i >= bpp else 0
                cur[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # noqa: PLR2004
            for i in range(stride):
                a = cur[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                cur[i] = (line[i] + pr) & 0xFF
        else:
            return None
        out[row * stride : (row + 1) * stride] = cur
        prev = cur
    arr = np.frombuffer(bytes(out), dtype=np.uint8).copy()
    shape = (height, width) if bpp == 1 else (height, width, bpp)
    return arr.reshape(shape)


def _load_spatial_uns(spatial_dir: Path, library_id: str) -> dict[str, Any] | None:
    """Build Scanpy/Squidpy-compatible uns['spatial'][library_id] dictionary."""
    if not spatial_dir.is_dir():
        return None
    entry: dict[str, Any] = {"images": {}, "scalefactors": {}, "metadata": {}}
    sf_path = spatial_dir / "scalefactors_json.json"
    if sf_path.is_file():
        with contextlib.suppress(OSError, ValueError):
            entry["scalefactors"] = json.loads(sf_path.read_text(encoding="utf-8"))
    for key, fname in (
        ("lowres", "tissue_lowres_image.png"),
        ("hires", "tissue_hires_image.png"),
    ):
        img_path = spatial_dir / fname
        if img_path.is_file():
            entry["metadata"][f"{key}_image_path"] = str(img_path)
            arr = _read_png_array(img_path)
            if arr is not None:
                entry["images"][key] = arr
    if not entry["images"] and not entry["scalefactors"]:
        return None
    entry["metadata"]["library_id"] = library_id
    return entry


_HDF5_MAGIC = b"\x89HDF\r\n\x1a\n"
_SUPERBLOCK_BYTES = 64


def check_hdf5_complete(path: Path, url: str) -> None:
    """
    Raise when an HDF5 file is shorter than its superblock EOF.

    Content-Length can match a truncated body. The superblock catches it and the
    error names the source URL.
    """
    try:
        with path.open("rb") as f:
            if f.read(8) != _HDF5_MAGIC:
                return
            # byte offsets below count from here, past the signature
            head = f.read(_SUPERBLOCK_BYTES)
    except OSError:
        return
    if len(head) < _SUPERBLOCK_BYTES:
        return

    stored_eof = hdf5_stored_eof(head)
    actual = path.stat().st_size
    if stored_eof and actual < stored_eof:
        msg = (
            f"{path.name} is truncated: {actual} bytes on disk, "
            f"{stored_eof} expected. The server served a short body for {url}. "
            f"Delete {path} and retry, or fetch it manually."
        )
        raise OSError(msg)


def gsm_in(name: str) -> str | None:
    """GSM id from a basename. GEO FTP dirs carry a GSM123nnn stub that is not one."""
    m = re.search(r"GSM\d+", name)
    return m.group(0) if m else None


_TRIPLET_ROLES = frozenset({Role.Mtx, Role.Barcodes, Role.Features})
_SINGLE_CELL_ROLES = frozenset({Role.Mtx, Role.H5, Role.H5ad, Role.H5mu, Role.Loom})

_ROLE_FMT = {
    Role.H5: "10x_h5",
    Role.H5ad: "h5ad",
    Role.H5mu: "h5mu",
    Role.Loom: "loom",
    Role.Rds: "rds",
    Role.Rcc: "rcc",
    Role.Dcc: "dcc",
    Role.Tar: "tar",
    Role.Table: "table",
}


def group(
    files: list[SuppFile], accession: str, assay: str | None = "rna"
) -> list[Unit]:
    """
    Group supplementary files into readable units.

    10x triplets group on a shared key (CellRanger dir, else the filename with
    its role token stripped). Everything else is its own unit. Within a sample,
    filtered output wins over raw, and a complete triplet or 10x h5 wins over
    a loose table.
    """
    units: list[Unit] = []
    triplets: dict[tuple[str | None, str], list[SuppFile]] = {}
    metadata: dict[str | None, list[SuppFile]] = {}
    # classify() skips SpaceRanger assets: they make no unit, they join one
    spatial = [f for f in files if f.role is Role.Skip and is_spatial_asset(f.name)]
    files = [f for f in files if f.role is not Role.Skip]

    single_cell = any(f.role in _SINGLE_CELL_ROLES for f in files)
    named = _named_triplets(files)
    in_named = {f.url for members in named.values() for f in members}

    for f in files:
        if f.role is Role.Metadata:
            # parked here, or the table reader reads annotation as counts
            metadata.setdefault(f.sample, []).append(f)
            continue
        if single_cell and f.role is Role.Table and is_loose_annotation(f.name):
            # kept as a unit too: the name cannot tell cell annotation from bulk counts
            metadata.setdefault(f.sample, []).append(f)
        if f.url in in_named:
            continue
        if f.role in _TRIPLET_ROLES:
            triplets.setdefault((f.sample, group_key(f.name)), []).append(f)
            continue
        units.append(
            Unit(
                label=f.sample or f.name,
                fmt=_ROLE_FMT[f.role],  # type: ignore[arg-type]
                files=[f],
                sample=f.sample,
                platform=f.platform,
            )
        )

    # after the 10x-named ones, as in R: of two equal units the first wins
    triplets.update(named)
    leftovers: dict[str | None, list[SuppFile]] = {}
    series_triplets = sum(sample is None for sample, _ in triplets)
    for (sample, key), members in triplets.items():
        if not {f.role for f in members} >= _TRIPLET_ROLES:
            leftovers.setdefault(sample, []).extend(members)
            continue
        units.append(
            Unit(
                # series-level triplets (Set1, Set2) are told apart by stem
                label=sample or (key if series_triplets > 1 else "") or accession,
                fmt="10x_mtx",
                files=members,
                sample=sample,
                platform=members[0].platform,
            )
        )

    units += _pair_leftovers(leftovers, accession)
    _attach_metadata(units, metadata)
    for unit in units:
        # a sample's own assets, never the series' as annotation is shared
        unit.spatial_files = spatial_for(
            unit, [f for f in spatial if f.sample == unit.sample]
        )
    return _prefer(units, assay)


def spatial_for(unit: Unit, files: list[SuppFile]) -> list[SuppFile]:
    """Keep the SpaceRanger files of a unit's own bin, lowres rather than hires."""
    want = unit.spatial_bin
    if want is not None:
        files = [f for f in files if spatial_bin_tag(f.name) in (None, want)]
    canon = [spatial_asset_name(f.name) for f in files]
    if "tissue_lowres_image.png" in canon:
        files = [
            f
            for f, c in zip(files, canon, strict=True)
            if c != "tissue_hires_image.png"
        ]
    return files


def _named_triplets(
    files: list[SuppFile],
) -> dict[tuple[str | None, str], list[SuppFile]]:
    """
    Triplets whose cell and gene files carry the submitter's names.

    The matrix is a lone .mtx or a table: GSE178430 deposits MatrixMarket as
    "_counts.txt" beside "_cellMeta.txt" and "_geneNames.txt". The cell file
    takes the barcodes role here and still annotates the unit.
    """
    out: dict[tuple[str | None, str], list[SuppFile]] = {}
    scopes: dict[str | None, list[SuppFile]] = {}
    for f in files:
        scopes.setdefault(f.sample, []).append(f)
    for sample, members in scopes.items():
        roles: dict[str, set[Role]] = {}
        for f in members:
            if f.role in _TRIPLET_ROLES:
                roles.setdefault(group_key(f.name), set()).add(f.role)

        # not already one of a complete 10x triplet
        spare = {
            f.url
            for f in members
            if f.role in _TRIPLET_ROLES and roles[group_key(f.name)] < _TRIPLET_ROLES
        }
        loose = {
            f.name: f
            for f in members
            if f.role in (Role.Table, Role.Metadata)
            or (f.role is not Role.Mtx and f.url in spare)
        }
        # a real .mtx takes its files before a table of the same stem can
        matrices = [f for f in members if f.role is Role.Mtx and f.url in spare]
        matrices += [f for f in members if f.role is Role.Table]
        bare = {name: bare_name(name) for name in loose}
        # every matrix against every loose name is quadratic in a large series
        if not _has_triplet_tails(bare.values()):
            continue
        for f in matrices:
            key = (sample, group_key(f.name))
            pair = _named_triplet(f.name, bare.items())
            if pair and key not in out:
                # popped: one matrix to a cell file and a gene file
                out[key] = [
                    replace(f, role=Role.Mtx),
                    replace(loose.pop(pair[0]), role=Role.Barcodes),
                    replace(loose.pop(pair[1]), role=Role.Features),
                ]
                del bare[pair[0]], bare[pair[1]]
    return out


def _attach_metadata(
    units: list[Unit], metadata: dict[str | None, list[SuppFile]]
) -> None:
    """Attach annotation by sample, plus series-level files to every unit."""
    shared = metadata.get(None, [])
    for unit in units:
        own = metadata.get(unit.sample, []) if unit.sample is not None else []
        # a loose table is its own unit too. It does not annotate itself
        unit.metadata_files = [f for f in [*own, *shared] if f not in unit.files]
        if unit.metadata_files:
            logger.debug(
                "%s: %d metadata file(s)", unit.label, len(unit.metadata_files)
            )


def _pair_leftovers(
    leftovers: dict[str | None, list[SuppFile]], accession: str
) -> list[Unit]:
    """
    Pair leftover 10x roles when each required role remains in a sample scope.

    With several files of a role, each matrix takes all of them as candidates.
    """
    out: list[Unit] = []
    for sample, members in leftovers.items():
        by_role: dict[Role, list[SuppFile]] = {}
        for f in members:
            by_role.setdefault(f.role, []).append(f)

        if by_role.keys() == _TRIPLET_ROLES and len(members) > len(_TRIPLET_ROLES):
            # names do not say which cell and gene file a matrix has. The read
            # step compares their lengths with the matrix
            names = [*by_role[Role.Barcodes], *by_role[Role.Features]]
            out += [
                Unit(
                    label=f.name,
                    fmt="10x_mtx",
                    files=[f, *names],
                    sample=sample,
                    platform=f.platform,
                )
                for f in by_role[Role.Mtx]
            ]
            continue
        if {r: len(v) for r, v in by_role.items()} != dict.fromkeys(_TRIPLET_ROLES, 1):
            logger.info(
                "incomplete 10x group for %s: %s, skipping",
                sample or accession,
                {str(r): [f.name for f in v] for r, v in by_role.items()},
            )
            continue

        files = [by_role[r][0] for r in (Role.Mtx, Role.Barcodes, Role.Features)]
        logger.info(
            "pairing 10x triplet for %s by role, names do not share a prefix: %s",
            sample or accession,
            [f.name for f in files],
        )
        out.append(
            Unit(
                label=sample or accession,
                fmt="10x_mtx",
                files=files,
                sample=sample,
                platform=files[0].platform,
            )
        )
    return out


_FMT_RANK = {
    "10x_mtx": 0,
    "10x_h5": 1,
    "h5ad": 2,
    "h5mu": 2,
    "loom": 3,
    "rds": 4,
    "tar": 5,
    "rcc": 6,
    "dcc": 6,
    "table": 6,
}


def _own_names(unit: Unit) -> list[str]:
    """Names that describe a unit: candidate name files describe other matrices too."""
    if unit.fmt == "10x_mtx" and len(unit.files) > len(_TRIPLET_ROLES):
        return [unit.files[0].name]
    return [f.name for f in unit.files]


def modality_of(unit: Unit) -> str | None:
    """Assay named in a unit's filenames, when present."""
    return modality_in(" ".join(_own_names(unit)))


def _prefer(units: list[Unit], assay: str | None = "rna") -> list[Unit]:
    """
    Mark one preferred unit per sample.

    Filtered output wins, then structured formats. Alternate units stay selectable.
    """
    by_sample: dict[str | None, list[Unit]] = {}
    for u in units:
        by_sample.setdefault(u.sample, []).append(u)

    has_per_sample = any(s is not None for s in by_sample)

    for sample, members in by_sample.items():
        if sample is not None and len(members) > 1:
            _label_distinctly(sample, members)
    _unique_labels(units)

    for sample, members in by_sample.items():
        ranks = [_unit_rank(u, assay) for u in members]
        top = min(ranks)
        best = members[ranks.index(top)]
        for u, rank in zip(members, ranks, strict=True):
            if sample is None:
                # tied series-level files are libraries, or copies of per-sample ones
                u.preferred = not has_per_sample and rank == top
            else:
                u.preferred = u is best

    return sorted(units, key=lambda u: (u.sample is None, u.label or ""))


def _unique_labels(units: list[Unit]) -> None:
    """Keep every unit reachable by label; duplicates hide later units."""
    seen: dict[str, int] = {}
    used: set[str] = set()
    for u in units:
        base = u.label or ""
        if base not in used:
            seen[base] = 0
            used.add(base)
            continue
        n = seen.get(base, 0) + 1
        while f"{base}_{n}" in used:
            n += 1
        seen[base] = n
        u.label = f"{base}_{n}"
        used.add(u.label)


def _label_distinctly(sample: str, members: list[Unit]) -> None:
    """
    Give each unit in a sample a unique label.

    Format alone collides for multi-assay samples.
    """
    for u in members:
        u.label = f"{sample}:{u.fmt}"
    if len({u.label for u in members}) == len(members):
        return
    for u in members:
        stem = u.files[0].name.rsplit("/", 1)[-1].split(".")[0]
        u.label = f"{sample}:{stem.removeprefix(sample).strip('._-') or u.fmt}"


# <GSE>_RAW.tar repacks the per-sample files; another series-level file adds data
_RAW_TAR = re.compile(r"GSE\d+_RAW\.tar$", re.IGNORECASE)


def _unit_rank(u: Unit, assay: str | None) -> tuple[int, int, int, bool, int, bool]:
    names = _own_names(u)
    joined = " ".join(names)
    modality = modality_rank(joined, assay)
    filtered = 0 if any(is_filtered(n) for n in names) else 1
    fmt_score = _FMT_RANK.get(u.fmt, 9)
    if u.fmt == "tar" and all(
        is_image_archive(f.name) or _RAW_TAR.search(f.name) for f in u.files
    ):
        fmt_score += 2
    # raw counts before a normalised copy of the same matrix
    normalised = any(is_normalised(n) for n in names)
    # a table that a triplet is named around comes after a real .mtx
    by_name = u.fmt == "10x_mtx" and ".mtx" not in u.files[0].name.lower()
    return (
        modality,
        filtered,
        fmt_score,
        normalised,
        spatial_bin_rank(joined),
        by_name,
    )


_GRID_RE = re.compile(r"^\d+x\d+$")


def infer_kind(  # noqa: PLR0911
    obs: pd.DataFrame, n_series_samples: int = 0
) -> tuple[Kind, list[str]]:
    """
    Infer bulk, single-cell, or unknown from row labels and shape.

    Intermediate shapes stay unknown because Smart-seq plates overlap them.
    """
    ev: list[str] = []
    n = len(obs)
    names = [str(i) for i in obs.index[:_LABELS_SAMPLED]]

    if mostly_barcodes(obs.index):
        return "single_cell", ["row labels look like cell barcodes"]

    if n > _BULK_MAX_OBS and mostly(obs.index, _GRID_RE):
        return "single_cell", ["row labels look like spatial grid coordinates"]

    gsm_cols = sum(bool(re.match(r"GSM\d+", x)) for x in names)
    if gsm_cols > len(names) * 0.5:
        ev.append("row labels are GSM accessions")
        return "bulk", ev

    ev.append(f"{n} observations")

    if n_series_samples and n <= n_series_samples:
        ev.append(
            f"no more observations than the {n_series_samples} samples in the series"
        )
        return "bulk", ev

    if n <= _BULK_MAX_OBS:
        return "bulk", ev
    if n >= _SC_MIN_OBS:
        return "single_cell", ev
    ev.append(f"between {_BULK_MAX_OBS} and {_SC_MIN_OBS}, could be a Smart-seq plate")
    return "unknown", ev


_MEMBER_SUFFIX_RE = re.compile(
    r"[._-]+("
    r"raw|filtered|unfiltered|norm|normalized|normalised|scaled|"
    r"gex|rna|adt|hto|atac|totalseq|citeseq|scrna|scrnaseq|"
    r"counts?|umi|matrix|mat|expr|expression|dge|data|processed|"
    r"seurat|sce|obj|object|feature|features|bc|barcodes?|gene|genes|peak|peaks"
    r")$",
    re.IGNORECASE,
)
_MEMBER_EXT_RE = re.compile(
    r"\.(rds|rdata|rda|h5ad|h5mu|h5|hdf5|loom|mtx|csv|tsv|txt|tab|rcc|dcc|tar|tgz|zip)$",
    re.IGNORECASE,
)
_GENERIC_MEMBER_SEGS = frozenset(
    {
        "filtered_feature_bc_matrix",
        "raw_feature_bc_matrix",
        "filtered_gene_bc_matrices",
        "raw_gene_bc_matrices",
        "filtered_peak_bc_matrix",
        "raw_peak_bc_matrix",
        "outs",
        "hg19",
        "hg38",
        "grch38",
        "mm10",
        "grcm38",
        "matrix",
        "barcodes",
        "features",
        "genes",
        "peaks",
    }
)


def member_sample_id(unit: Unit) -> str | None:
    """
    Return the sample or member ID in a unit's label or filename.

    ``"HN1_gex_raw_counts.rds"`` -> ``"HN1"``,
    ``"HN40-3-05_gex_raw_counts.rds"`` -> ``"HN40-3-05"``,
    ``"S1/filtered_feature_bc_matrix"`` -> ``"S1"``.
    """
    if unit.member_id:
        return unit.member_id
    # group_key() lowercases the label
    raw = (unit.files[0].name if unit.files else None) or unit.label
    if not raw:
        return None
    parts = [p for p in str(raw).split("/") if p and p != "."]
    if not parts:
        return None
    seg = parts[-1]
    for p in reversed(parts):
        cand = _MEMBER_EXT_RE.sub("", _COMPRESSION_SUFFIX.sub("", p.lower()))
        if cand not in _GENERIC_MEMBER_SEGS:
            seg = p
            break
    stem = _MEMBER_EXT_RE.sub("", _COMPRESSION_SUFFIX.sub("", seg))
    while True:
        next_stem = _MEMBER_SUFFIX_RE.sub("", stem)
        if next_stem == stem or not next_stem:
            break
        stem = next_stem
    return stem or None
