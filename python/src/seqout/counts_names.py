"""File-role classification and optional-dependency loading."""

from __future__ import annotations

import importlib
import logging
import re
from enum import StrEnum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)


_EXTRA_HINTS = {
    "scipy": "counts",
    "h5py": "counts",
    "anndata": "counts",
}


def _require(module: str) -> Any:
    """Import an optional dependency or raise with the extra that provides it."""
    try:
        return importlib.import_module(module)
    except ImportError as e:
        extra = _EXTRA_HINTS.get(module.split(".", 1)[0], "counts")
        msg = (
            f"reading this format needs {module!r}, from the optional "
            f"{extra!r} extra. install with: uv add 'seqout[{extra}]'"
        )
        raise ImportError(msg) from e


class Role(StrEnum):
    """Supplementary file role for grouping and dispatch."""

    Mtx = "mtx"
    Barcodes = "barcodes"
    Features = "features"
    H5 = "h5"
    H5ad = "h5ad"
    H5mu = "h5mu"
    Loom = "loom"
    Rds = "rds"
    Rcc = "rcc"
    Dcc = "dcc"
    Table = "table"
    Tar = "tar"
    Metadata = "metadata"
    Skip = "skip"


_META_NAME_HINTS = (
    # "metada": the whole word, and the "metada.tsv" some submitters write
    "metada",
    "metatable",
    "meta_data",
    "meta-data",
    "meta.data",
    "_meta.",
    ".meta.",
    "cell_meta",
    "cellmeta",
    "annotation",
    "annot",
    "celltype",
    "cell_type",
    "cell.type",
    "cell_label",
    "cell2patient",
    "phenotype",
    "pdata",
    "obs.csv",
    "obs.tsv",
    # BD Rhapsody's per-cell tables beside its MolsPerCell counts
    "vdj_percell",
    "sample_tag_calls",
    # Spatial coordinate tables (Slide-seq, Curio Seeker, Stereo-seq)
    "coords",
    "coordinates",
    "beadlocations",
    "bead_locations",
    "spatial_info",
    "spatial_locations",
)

_COUNTS_NAME_HINTS = (
    "count",
    "matrix",
    "expr",
    "umi",
    "tpm",
    "fpkm",
    "cpm",
    "rpkm",
    "dge",
)

# headers that name the cell (BD Rhapsody, Xenium, MERSCOPE, Slide-seq)
CELL_ID_HEADERS = frozenset(
    {
        "cell_index",
        "cell_id",
        "cellid",
        "entityid",
        "entity_id",
        "barcode",
        "barcodes",
        "spot_id",
    }
)
# ids that a float rounds: MERSCOPE EntityIDs and zeros at the start
LONG_ID_RE = re.compile(r"^(\d{15,}|0\d+)$")
# annotation only beside a single-cell matrix. alone, as likely bulk counts
_LOOSE_ANNOTATION = re.compile(
    r"(^|[._-])(clusters?|clustering|info|samples?|cells?|cellinfo|labels?|idents?"
    r"|coldata|obs|batch(es)?)$"
)

# "…_Raw_Counts_metaData.csv" annotates the counts that it names
_ENDS_IN_METADATA = re.compile(r"[._-]meta[._-]?data\.[a-z]+$")

_EMBEDDED_METADATA_FORMATS = frozenset({"rds", "h5ad", "h5mu", "loom"})

_SIDECARS = (
    "readme",
    "md5sum",
    # MAGE-TAB descriptors of an ArrayExpress or GEA experiment
    ".idf.txt",
    ".sdrf.txt",
    # visium/spatial sidecars are auxiliary tables
    "tissue_positions",
    "scalefactors",
    "web_summary",
    "metrics_summary",
    # tables with no counts
    "clonotypes",
    "deseq2",
    "feature_ref",
    ".maf.",
    # cellranger-dna copy number, with no gene counts
    "cnv_data.h5",
    # the row or column names of a matrix in another file
    # receptor clonotypes of a sample
    "_tcr.csv",
    "_tcr.tsv",
    "_tcr.txt",
    "_bcr.csv",
    "_bcr.tsv",
    "_bcr.txt",
)

_FRAGMENTS_SUFFIX = re.compile(r"\.(tsv|bed|txt)(\.(gz|bgz|bz2|xz))?$")
_COMPRESSION_SUFFIX = re.compile(r"\.(gz|bgz|bz2|xz)$", re.IGNORECASE)
_SPATIAL_BIN_RE = re.compile(
    r"(?:^|[/_.-])(?:square_)?0*(2|8|16)um(?:[/_.-]|$)", re.IGNORECASE
)
_SPATIAL_SIDECAR_RE = re.compile(
    r"(^|[._-])(detected_transcripts|transcripts|tx_file|cell_boundaries|"
    r"nucleus_boundaries|polygons|fov_positions|probe_set|probe_panel|"
    r"slide_file|micron_to_mosaic_pixel_transform|imagealignment|alignment_file|"
    r"loupe|molecule_info|feature_slice)([._-]|$)"
)
_IMAGE_ARCHIVE_RE = re.compile(
    r"(rawimage|(^|[._-])(images?|he_images?|morphology_mip)([._-]|\.))"
)


def is_fragments(name: str) -> bool:
    """
    Whether a file is an ATAC fragments file.

    Submitters spell it fragments.tsv.gz, atac_fragments.tsv.gz,
    filtered-fragments.tsv.gz and .atac.fragments.bed.gz.
    """
    low = name.lower()
    return "fragments" in low and _FRAGMENTS_SUFFIX.search(low) is not None


def is_spatial_positions(name: str) -> bool:
    """Whether a file is a 10x SpaceRanger tissue_positions table."""
    return (spatial_asset_name(name) or "").startswith("tissue_positions")


# (name part, extensions, canonical name). The first row that fits wins
_SPATIAL_ASSETS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("tissue_positions_list", (".csv", ".tsv", ".txt"), "tissue_positions_list.csv"),
    ("tissue_positions", (".csv", ".tsv", ".txt"), "tissue_positions.csv"),
    ("tissue_positions", (".parquet",), "tissue_positions.parquet"),
    ("scalefactors_json", (".json",), "scalefactors_json.json"),
    ("tissue_lowres_image", (".png",), "tissue_lowres_image.png"),
    ("tissue_hires_image", (".png",), "tissue_hires_image.png"),
)


def spatial_asset_name(name: str) -> str | None:
    """Canonical SpaceRanger filename for a spatial asset, or None."""
    stem = bare_name(name)
    for part, extensions, canonical in _SPATIAL_ASSETS:
        if any(stem.endswith(f"{part}{ext}") for ext in extensions):
            return canonical
    return None


def is_spatial_asset(name: str) -> bool:
    """Whether a file is a 10x SpaceRanger spatial coordinate, scale or image file."""
    return spatial_asset_name(name) is not None


def spatial_bin_tag(text: str) -> str | None:
    """Return '002um', '008um', or '016um' when named in a Visium HD path."""
    m = _SPATIAL_BIN_RE.search(text)
    return f"{int(m.group(1)):03d}um" if m else None


def spatial_bin_rank(text: str) -> int:
    """Rank cellular-scale Visium HD bins ahead of 2 um sub-cellular grids."""
    tag = spatial_bin_tag(text)
    if tag is None or tag == "016um":
        return 0
    return 1 if tag == "008um" else 2


def is_image_archive(name: str) -> bool:
    """Whether a tar archive name marks raw microscopy images."""
    low = name.lower().rsplit("/", 1)[-1]
    return bool(_IMAGE_ARCHIVE_RE.search(low)) and not any(
        h in low for h in _COUNTS_NAME_HINTS
    )


def _is_spatial_sidecar(low: str) -> bool:
    return bool(_SPATIAL_SIDECAR_RE.search(low)) and not any(
        h in low for h in _COUNTS_NAME_HINTS
    )


_BARCODE_NAMES = (
    "barcodes.tsv",
    "barcodes.csv",
    "barcodes.txt",
    "_barcodes.",
    ".barcodes.",
    # R exports the dimnames of a genes-by-cells matrix as two tables
    "_colnames.",
)
# Protein panels use proteins as row labels. The accessibility atlas uses .txt.
# cellranger-atac rows are peaks.bed. A lone peak list makes no unit
_FEATURE_NAMES = (
    "features.tsv",
    "genes.tsv",
    "features.csv",
    "genes.csv",
    "features.txt",
    "genes.txt",
    "proteins.tsv",
    "proteins.csv",
    ".proteins.",
    "_proteins.",
    "peaks.bed",
    "_rownames.",
)

_ROLE_TOKENS = (
    "matrix.mtx",
    "barcodes.tsv",
    "features.tsv",
    "genes.tsv",
    "barcodes.csv",
    "features.csv",
    "genes.csv",
    "matrix.csv",
    "barcodes.txt",
    "features.txt",
    "genes.txt",
    "proteins.tsv",
    "proteins.csv",
    "proteins.txt",
    "peaks.bed",
    # last: "matrix.mtx" must come before the bare extension
    "mtx",
)

_TENX_DIRS = re.compile(
    r"(filtered|raw)_(feature_bc_matrix|gene_bc_matrices|peak_bc_matrix)",
    re.IGNORECASE,
)


def bare_name(name: str) -> str:
    """Lower-case basename without a compression suffix."""
    return _COMPRESSION_SUFFIX.sub("", name.lower().rsplit("/", 1)[-1])


def classify(name: str) -> Role:  # noqa: PLR0911
    """Return the role of a supplementary file, from its name alone."""
    low = name.lower().rsplit("/", 1)[-1]
    stem = bare_name(name)

    if any(s in low for s in _BARCODE_NAMES):
        return Role.Barcodes
    if any(s in low for s in _FEATURE_NAMES):
        return Role.Features
    if ".mtx" in stem:
        return Role.Mtx
    # metadata classification follows matrix formats because h5ad/loom/h5mu carry counts
    if (
        stem.endswith((".csv", ".tsv", ".txt", ".tab", ".rds", ".rda", ".rdata"))
        and any(h in low for h in _META_NAME_HINTS)
        and (
            not any(h in low for h in _COUNTS_NAME_HINTS)
            or _ENDS_IN_METADATA.search(stem) is not None
        )
    ):
        return Role.Metadata
    if (
        stem.endswith(".parquet")
        and not any(s in low for s in _SIDECARS)
        and not _is_spatial_sidecar(low)
        and not any(h in low for h in _COUNTS_NAME_HINTS)
        and (
            any(h in low for h in _META_NAME_HINTS)
            or _LOOSE_ANNOTATION.search(stem[:-8]) is not None
        )
    ):
        return Role.Metadata
    # fragments go through is_fragments so the two spellings cannot diverge
    if (
        is_fragments(low)
        or any(s in low for s in _SIDECARS)
        or _is_spatial_sidecar(low)
    ):
        return Role.Skip
    if stem.endswith(".h5ad"):
        return Role.H5ad
    if stem.endswith(".h5mu"):
        return Role.H5mu
    if stem.endswith(".loom"):
        return Role.Loom
    if stem.endswith((".h5", ".hdf5")):
        return Role.H5
    if stem.endswith((".rds", ".rda", ".rdata")):
        return Role.Rds
    if stem.endswith(".rcc"):
        return Role.Rcc
    if stem.endswith(".dcc"):
        return Role.Dcc
    # a zip is read as a tar is
    if ".tar" in stem or stem.endswith((".tgz", ".zip")):
        return Role.Tar
    if stem.endswith((".csv", ".tsv", ".txt", ".tab")):
        return Role.Table
    return Role.Skip


def is_loose_annotation(name: str) -> bool:
    """
    Whether a table's name ends in a generic annotation word.

    `group()` reads such a table as per-cell annotation only when the same
    record also ships a single-cell matrix. `classify()` alone leaves it a table.
    """
    low = name.lower().rsplit("/", 1)[-1]
    stem = bare_name(name)
    if not stem.endswith((".csv", ".tsv", ".txt", ".tab")):
        return False
    return _LOOSE_ANNOTATION.search(stem[:-4]) is not None and not any(
        h in low for h in _COUNTS_NAME_HINTS
    )


def file_role(name: str) -> str:
    """
    Name what a supplementary file is, from its file name or URL alone.

    One of "mtx", "barcodes", "features", "h5", "h5ad", "h5mu", "loom",
    "rds", "rcc", "dcc", "table", "tar", "metadata" or "skip".
    """
    return classify(name).value


def group_key(name: str) -> str:
    """
    Shared key for files in one 10x unit.

    CellRanger directories group first. Otherwise terminal role tokens are
    stripped from compressed basenames.
    """
    parts = name.split("/")
    for i, seg in enumerate(parts[:-1]):
        if _TENX_DIRS.search(seg):
            return "/".join(parts[: i + 1]).lower()

    low = bare_name(parts[-1])
    for token in _ROLE_TOKENS:
        if low.endswith(token):
            return low[: -len(token)].rstrip("._-")
    return low


# submitter-named triplet: "pbmc_count_matrix.mtx", "pbmc_cell.tsv", "pbmc_gene.tsv"
_MATRIX_TAIL = re.compile(r"[._-]?(counts?)?[._-]?(matrix)?\.(mtx|txt|tsv)$")
_CELL_TAIL = re.compile(
    r"^[._-]?(cell|barcode)s?[._-]?(meta(data)?|names?|info|ids?)?\.(tsv|csv|txt)$"
)
_GENE_TAIL = re.compile(
    r"^[._-]?(gene|feature)s?[._-]?(names?|info|ids?|symbols?)?\.(tsv|csv|txt)$"
)
# the same tails anywhere in a name: no stem can have a triplet without both
_ANY_CELL_TAIL = re.compile(_CELL_TAIL.pattern.removeprefix("^"))
_ANY_GENE_TAIL = re.compile(_GENE_TAIL.pattern.removeprefix("^"))


def named_triplet(matrix: str, names: list[str]) -> tuple[str, str] | None:
    """
    Find the cell and gene files a matrix file is named after.

    Returns their names when exactly one of each shares the matrix's stem.
    Beside "pbmc_cell.tsv", a "pbmc_cell_metadata.tsv" is annotation: the
    plain name is the one taken.
    """
    return _named_triplet(matrix, [(name, bare_name(name)) for name in names])


def _has_triplet_tails(bare_names: Iterable[str]) -> bool:
    """Whether some name can be a cell file and some name a gene file."""
    bare = list(bare_names)
    return any(_ANY_CELL_TAIL.search(b) for b in bare) and any(
        _ANY_GENE_TAIL.search(b) for b in bare
    )


def _named_triplet(
    matrix: str, names: Iterable[tuple[str, str]]
) -> tuple[str, str] | None:
    """Find a matrix's cell and gene files among (name, bare name) pairs."""
    low = bare_name(matrix)
    stem = _MATRIX_TAIL.sub("", low)
    if not stem or stem == low:
        return None
    found: dict[str, list[tuple[str, bool]]] = {"cell": [], "gene": []}
    for name, other in names:
        if name == matrix or not other.startswith(stem):
            continue
        for kind, tail in (("cell", _CELL_TAIL), ("gene", _GENE_TAIL)):
            hit = tail.match(other[len(stem) :])
            if hit:
                found[kind].append((name, hit.group(2) is None))
    picked = []
    for candidates in found.values():
        plain = [name for name, is_plain in candidates if is_plain]
        chosen = plain if len(candidates) > 1 else [n for n, _ in candidates]
        if len(chosen) != 1:
            return None
        picked.append(chosen[0])
    return picked[0], picked[1]


def is_filtered(name: str) -> bool:
    """CellRanger filtered output, preferred over raw when both exist."""
    low = name.lower()
    return "filtered" in low and "unfiltered" not in low


_NORMALISED = re.compile(r"norm|scaled")
_NOT_NORMALISED = re.compile(r"(^|[._-])raw([._-]|$)|abnorm|nonnorm|unnorm")


def is_normalised(name: str) -> bool:
    """Whether a file name marks a normalised matrix. Raw wins when both appear."""
    low = name.lower().rsplit("/", 1)[-1]
    return bool(_NORMALISED.search(low)) and not _NOT_NORMALISED.search(low)


# CITE-seq, hashing, and multiome assays appear in filenames and Seurat slots
_MODALITY_TOKENS = {
    "rna": ("_rna", "rna_", "gex", "geneexp"),
    "adt": ("_adt", "adt_", "antibod", "_ab_", "_prot", "citeseq"),
    "hto": ("_hto", "hto_", "hashing", "hashtag"),
    "atac": ("_atac", "atac_", "peak"),
}


# "external" and "maternal" hold "rna" too
_BARE_RNA = re.compile(r"(?<![eu])rna")


def modality_in(text: str) -> str | None:
    """Assay named in a filename or an object path, when one is named."""
    low = text.lower()
    for assay, tokens in _MODALITY_TOKENS.items():
        bare = _BARE_RNA.search(low) if assay == "rna" else assay in low
        if bare or any(t in low for t in tokens):
            return assay
    return None


def modality_rank(text: str, assay: str | None) -> int:
    """Rank matches ahead of unnamed assays, and unnamed ahead of mismatches."""
    found = modality_in(text)
    if assay is None or found is None:
        return 1
    return 0 if found == assay else 2
