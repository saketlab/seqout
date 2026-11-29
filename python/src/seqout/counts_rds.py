"""
Read .rds, .rda, and .RData counts objects.

Pure-Python parsing extracts sparse and dense matrices plus cell/gene metadata
from common R containers and workspaces (Seurat v2-v5, SingleCellExperiment,
SummarizedExperiment, DESeqDataSet, ExpressionSet, edgeR DGEList, limma EList,
Matrix, matrix, and data.frame). Rscript exports objects only R can unwrap.
"""

from __future__ import annotations

import importlib
import logging
import shutil
import subprocess
import tempfile
import warnings
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_numeric_dtype

from seqout.counts_io import _gunzip_beside, read_metadata
from seqout.counts_model import detect_spatial_coords, mostly_barcodes
from seqout.counts_names import _require, modality_rank
from seqout.counts_readers import (
    _SPARSE_AUTO_ELEMENTS,
    _annotation_columns,
    _dense_blocks_to_csr,
    read_10x_mtx,
)

logger = logging.getLogger(__name__)


_RDS_EXPORT_R = r"""
suppressPackageStartupMessages(library(Matrix))
args <- commandArgs(trailingOnly = TRUE)
path <- args[1]
out <- args[2]

load_any <- function(p) {
    con <- gzcon(gzfile(p, "rb"))
    on.exit(close(con), add = TRUE)
    tryCatch(readRDS(con), error = function(e) {
        env <- new.env(parent = emptyenv())
        con2 <- gzcon(gzfile(p, "rb"))
        on.exit(close(con2), add = TRUE)
        loaded <- tryCatch(load(con2, envir = env), error = function(e2) character(0))
        objs <- Filter(
            function(x) {
                isS4(x) || is.matrix(x) || is.data.frame(x) ||
                    inherits(x, c("DGEList", "EList"))
            },
            mget(loaded, envir = env)
        )
        if (length(objs) == 0L) stop(e)
        non_tables <- Filter(function(x) !is.data.frame(x), objs)
        pool <- if (length(non_tables) > 0L) non_tables else objs
        pool[[which.max(vapply(pool, utils::object.size, numeric(1)))]]
    })
}

obj <- load_any(path)

counts <- if (inherits(obj, "Seurat")) {
    tryCatch(
        SeuratObject::GetAssayData(obj, layer = "counts"),
        error = function(e) SeuratObject::GetAssayData(obj, slot = "counts")
    )
} else if (inherits(obj, "SummarizedExperiment")) {
    tryCatch(
        SummarizedExperiment::assay(obj, "counts"),
        error = function(e) SummarizedExperiment::assay(obj, 1)
    )
} else if (inherits(obj, "cell_data_set")) {
    SingleCellExperiment::counts(obj)
} else if (inherits(obj, "ExpressionSet")) {
    Biobase::exprs(obj)
} else if (inherits(obj, "DGEList")) {
    obj$counts
} else if (inherits(obj, "EList")) {
    obj$E
} else if (is.list(obj) && !is.data.frame(obj) && length(obj) == 1) {
    obj[[1]]
} else {
    obj
}

if (is.data.frame(counts)) {
    num <- vapply(counts, is.numeric, logical(1))
    counts <- as.matrix(counts[, num, drop = FALSE])
}
counts <- as(as(counts, "CsparseMatrix"), "generalMatrix")

genes <- rownames(counts)
cells <- colnames(counts)
if (is.null(genes)) genes <- paste0("gene", seq_len(nrow(counts)))
if (is.null(cells)) cells <- paste0("cell", seq_len(ncol(counts)))

obs_meta <- if (inherits(obj, "Seurat")) {
    md <- obj@meta.data
    has_img <- "images" %in% slotNames(obj) && length(obj@images) > 0L
    if (has_img && requireNamespace("SeuratObject", quietly = TRUE)) {
        tc <- tryCatch(
            SeuratObject::GetTissueCoordinates(obj),
            error = function(e) NULL
        )
        if (is.data.frame(tc) && nrow(tc) > 0L) {
            cc <- match("cell", tolower(names(tc)), nomatch = 0L)
            ids <- if (cc > 0L) as.character(tc[[cc]]) else rownames(tc)
            nc <- which(vapply(tc, is.numeric, logical(1)))
            if (length(nc) >= 2L && length(ids) == nrow(tc)) {
                idx <- match(rownames(md), ids)
                md$spatial_x <- as.numeric(tc[[nc[1]]][idx])
                md$spatial_y <- as.numeric(tc[[nc[2]]][idx])
            }
        }
    }
    md
} else if (inherits(obj, "SummarizedExperiment")) {
    md <- as.data.frame(SummarizedExperiment::colData(obj))
    has_sc <- "int_colData" %in% slotNames(obj) &&
        "spatialCoords" %in% names(obj@int_colData)
    if (has_sc) {
        sc <- as.matrix(obj@int_colData[["spatialCoords"]])
        if (nrow(sc) == nrow(md) && ncol(sc) >= 2L) {
            md$spatial_x <- as.numeric(sc[, 1])
            md$spatial_y <- as.numeric(sc[, 2])
        }
    }
    md
} else if (inherits(obj, "ExpressionSet")) {
    Biobase::pData(obj)
} else if (inherits(obj, "DGEList")) {
    obj$samples
} else if (inherits(obj, "EList")) {
    obj$targets
} else NULL

var_meta <- if (inherits(obj, "SummarizedExperiment")) {
    as.data.frame(SummarizedExperiment::rowData(obj))
} else if (inherits(obj, "ExpressionSet")) {
    Biobase::fData(obj)
} else if (inherits(obj, c("DGEList", "EList"))) {
    obj$genes
} else NULL

dump_meta <- function(df, file) {
    if (!is.null(df) && is.data.frame(df) && ncol(df) > 0L) {
        num <- vapply(df, is.numeric, logical(1))
        df[num] <- lapply(df[num], function(x) sprintf("%.17g", x))
        write.table(df, file, sep = "\t", quote = FALSE, col.names = NA)
    }
}
dump_meta(obs_meta, file.path(out, "obs.tsv"))
dump_meta(var_meta, file.path(out, "var.tsv"))

# invisible(): Rscript auto-prints writeMM NULL returns.
invisible(writeMM(counts, file.path(out, "matrix.mtx")))
writeLines(as.character(cells), file.path(out, "barcodes.tsv"))
writeLines(as.character(genes), file.path(out, "features.tsv"))
cat(class(obj)[1], "\n", sep = "")
"""


_MAX_WALK_NODES = 20000

_CSC_CLASSES = {"dgCMatrix", "lgCMatrix", "ngCMatrix"}
_COO_CLASSES = {"dgTMatrix", "lgTMatrix", "ngTMatrix"}
_CSR_CLASSES = {"dgRMatrix", "lgRMatrix", "ngRMatrix"}
_SPARSE_CLASSES = _CSC_CLASSES | _COO_CLASSES | _CSR_CLASSES
_DENSE_S4_CLASSES = {"dgeMatrix", "lgeMatrix"}

_LAYER_PREFERENCE = ("counts", "raw", "exprs", "data")
# embeddings, graphs, and scaled residuals live beside counts in S4 objects
_NON_COUNTS_PATHS = (
    "/graphs",
    "/reductions",
    "/neighbors",
    "/images",
    "/commands",
    "/tools",
    "scale.data",
    "var.features",
    "dispersion",
)

_OBS_META_TOKENS = (
    "meta.data",
    "coldata",
    "colddata",
    "phenodata",
    "/samples",
    "/targets",
)
_VAR_META_TOKENS = (
    "rowdata",
    "elementmetadata",
    "featuredata",
    "rowranges",
    "/genes",
)


def _is_dataarray(node: Any) -> bool:
    """Whether a parsed node quacks like an xarray DataArray."""
    return getattr(node, "dims", None) is not None and hasattr(node, "coords")


def _slots(node: Any) -> dict[str, Any] | None:
    """Named children of a parsed R node."""
    if isinstance(node, (pd.DataFrame, np.ndarray)):
        return None
    if _is_dataarray(node):
        return None
    if hasattr(node, "__dict__") and vars(node):
        return dict(vars(node))
    if isinstance(node, dict):
        return {str(k): v for k, v in node.items()}
    if isinstance(node, (list, tuple)):
        return {str(i): v for i, v in enumerate(node)}
    return None


def _r_class(node: Any) -> str:
    if hasattr(node, "__dict__"):
        cls = vars(node).get("class")
    elif isinstance(node, dict):
        cls = node.get("class")
    else:
        cls = None
    if cls is None:
        return ""
    if isinstance(cls, (str, bytes)):
        return str(cls)
    return str(cls[0]) if hasattr(cls, "__len__") and len(cls) else str(cls)


def _is_excluded_path(path: str) -> bool:
    return any(tok in path for tok in _NON_COUNTS_PATHS)


def _is_2d_numeric_array(node: Any) -> bool:
    if _is_dataarray(node):
        if len(node.dims) != 2:  # noqa: PLR2004
            return False
        arr = np.asarray(node)
        return arr.ndim == 2 and arr.size > 0 and np.issubdtype(arr.dtype, np.number)  # noqa: PLR2004
    if isinstance(node, np.ndarray):
        return (
            node.ndim == 2  # noqa: PLR2004
            and node.size > 0
            and np.issubdtype(node.dtype, np.number)
        )
    return False


def _find_matrices(
    root: Any, max_nodes: int = _MAX_WALK_NODES
) -> tuple[
    list[tuple[str, Any, tuple[Any, ...]]],
    list[tuple[str, Any, tuple[Any, ...]]],
    list[tuple[str, pd.DataFrame]],
]:
    """Walk the R object graph for sparse matrices, 2D dense arrays, and frames."""
    sparse_found: list[tuple[str, Any, tuple[Any, ...]]] = []
    dense_found: list[tuple[str, Any, tuple[Any, ...]]] = []
    frames_found: list[tuple[str, pd.DataFrame]] = []
    queue = deque([("", root, ())])
    seen: set[int] = set()

    while queue and len(seen) < max_nodes:
        path, node, ancestors = queue.popleft()
        if id(node) in seen:
            continue
        seen.add(id(node))

        if _is_excluded_path(path):
            continue

        cls = _r_class(node)
        if cls in _SPARSE_CLASSES:
            sparse_found.append((path, node, ancestors))
            continue
        if cls in _DENSE_S4_CLASSES or _is_2d_numeric_array(node):
            # Seurat v5 stores cell/feature membership masks as 2D bool DataArrays
            arr_dtype = getattr(node, "dtype", None)
            if arr_dtype is not None and np.issubdtype(arr_dtype, np.bool_):
                continue
            dense_found.append((path, node, ancestors))
            continue

        frame = _as_frame(node)
        if frame is not None and not frame.empty:
            frames_found.append((path, frame))
            continue

        slots = _slots(node)
        if not slots:
            continue
        for key, child in slots.items():
            if key in ("class", "factors", "Dimnames"):
                continue
            queue.append((f"{path}/{key}".lower(), child, (*ancestors, node)))
    return sparse_found, dense_found, frames_found


def _labels(node: Any, n: int) -> list[str] | None:
    """Length-n labels from an R names container."""
    if node is None:
        return None
    coords = getattr(node, "coords", None)
    if coords is not None:
        for coord in coords.values():
            if len(coord) == n:
                return [str(v) for v in coord.to_numpy()]
        return None
    try:
        if len(node) == n and not isinstance(node, (str, bytes)):
            return [str(v) for v in node]
    except TypeError:
        return None
    return None


def _axis_names(
    dimnames: Any,
    axis: int,
    ancestors: tuple[Any, ...],
    slot: str,
    n: int,
    prefix: str,
    fallback: pd.Series | None = None,
) -> list[str]:
    """Names for one axis: the matrix's own Dimnames, else the enclosing assay's."""
    try:
        own = _labels(dimnames[axis], n)
    except (TypeError, IndexError, KeyError):
        own = None
    if own:
        return own

    for ancestor in reversed(ancestors):
        slots = _slots(ancestor) or {}
        found = _labels(slots.get(slot), n)
        if found:
            return found
        # SummarizedExperiment stores feature names on rowRanges@NAMES
        if slot == "features" and "rowRanges" in slots:
            rr = _slots(slots["rowRanges"]) or {}
            rr_names = _labels(rr.get("NAMES"), n)
            if rr_names:
                return rr_names

    # DropletUtils::read10xCounts() leaves the names in colData and rowData
    if fallback is not None and len(fallback) == n and fallback.is_unique:
        return [str(v) for v in fallback]
    if fallback is not None and len(fallback.index) == n and fallback.index.is_unique:
        idx = [str(v) for v in fallback.index]
        if idx != [str(i) for i in range(n)] and idx != [str(i + 1) for i in range(n)]:
            return idx

    logger.warning(
        "no %s names in the R object; falling back to positional %s1..%s%d",
        slot,
        prefix,
        prefix,
        n,
    )
    return [f"{prefix}{i + 1}" for i in range(n)]


def _v5_names(assay: dict[str, Any], slot: str, layer: str) -> list[str] | None:
    """
    Names of one layer of a Seurat v5 assay.

    The assay keeps one truth table of names by layers for its cells and one
    for its features. The layers themselves carry no names.
    """
    table = assay.get(slot)
    dims = getattr(table, "dims", ())
    if len(dims) != 2:  # noqa: PLR2004
        return None
    layers = [str(v).lower() for v in table.coords[dims[1]].to_numpy()]
    if layer not in layers:
        return None
    held = np.asarray(table)[:, layers.index(layer)].astype(bool)
    return [str(v) for v in table.coords[dims[0]].to_numpy()[held]]


def _sparse_to_csc(cls: str, slots: dict[str, Any], shape: tuple[int, int]) -> Any:
    """Build a (n_genes, n_cells) CSC matrix from a dgC/dgT/dgR/lgC/ngC slot map."""
    sparse = _require("scipy.sparse")
    by_row = cls in _CSC_CLASSES or cls in _COO_CLASSES
    idx = np.asarray(slots["i" if by_row else "j"], dtype=np.int32)
    # a pattern matrix has no x slot: every stored entry is a one
    x = (
        np.asarray(slots["x"], dtype=np.float32)
        if "x" in slots
        else np.ones(len(idx), dtype=np.float32)
    )
    if cls in _CSC_CLASSES:
        p = np.asarray(slots["p"], dtype=np.int32)
        return sparse.csc_matrix((x, idx, p), shape=shape)
    if cls in _COO_CLASSES:
        j = np.asarray(slots["j"], dtype=np.int32)
        return sparse.coo_matrix((x, (idx, j)), shape=shape).tocsc()
    p = np.asarray(slots["p"], dtype=np.int32)
    return sparse.csr_matrix((x, idx, p), shape=shape).tocsc()


def _v5_counts(
    matrices: list[tuple[str, Any, tuple[Any, ...]]], chosen: str
) -> tuple[Any, list[str], list[str]] | None:
    """
    Genes x cells of a Seurat v5 assay, with names, or None for any other object.

    An assay split by sample holds one layer for each (counts.a, counts.b),
    with the features that sample kept. They are bound back into one matrix,
    in the assay's own cell order, which is the order of meta.data.
    """
    sparse = _require("scipy.sparse")
    parent, _, layer = chosen.rpartition("/")
    if not parent.endswith("/layers"):
        return None
    parts = []
    assay: dict[str, Any] = {}
    for path, node, ancestors in matrices:
        base, _, name = path.rpartition("/")
        if base != parent or name.split(".")[0] != layer.split(".")[0]:
            continue
        assay = next(
            (s for a in reversed(ancestors) if "cells" in (s := _slots(a) or {})), {}
        )
        slots = _slots(node) or {}
        genes = _v5_names(assay, "features", name)
        cells = _v5_names(assay, "cells", name)
        if genes is None or cells is None:
            return None
        if [len(genes), len(cells)] != [int(d) for d in slots.get("Dim", ())]:
            return None
        parts.append((_r_class(node), slots, genes, cells))

    if not parts:
        return None
    every = [str(v) for v in assay["features"].coords["dim_0"].to_numpy()]
    row_of = pd.Index(every)
    mats = []
    for cls, slots, genes, cells in parts:
        sub = _sparse_to_csc(cls, slots, (len(genes), len(cells)))
        mats.append(
            sparse.csc_matrix(
                (sub.data, row_of.get_indexer(genes)[sub.indices], sub.indptr),
                shape=(len(every), len(cells)),
            )
        )
    names = [c for _, _, _, cells in parts for c in cells]
    order = [str(v) for v in assay["cells"].coords["dim_0"].to_numpy()]
    held = set(names)
    order = [c for c in order if c in held]
    # an unsplit assay is already whole and in order, and a bind copies it twice
    bound = mats[0] if len(mats) == 1 else sparse.hstack(mats, format="csc")
    if names != order:
        bound = bound[:, pd.Index(names).get_indexer(order)]
    return bound, every, order


def _layer_rank(path: str, assay: str | None) -> tuple[int, int, int]:
    """Order matrices by assay, layer preference, and path length."""
    modality = modality_rank(path, assay)
    for i, token in enumerate(_LAYER_PREFERENCE):
        if token in path:
            return (modality, i, len(path))
    if path.endswith("/e") or "/e/" in path:
        return (modality, len(_LAYER_PREFERENCE), len(path))
    return (modality, len(_LAYER_PREFERENCE) + 1, len(path))


def _as_frame(node: Any) -> pd.DataFrame | None:
    """Return a parsed R table as a DataFrame: data.frame or Bioconductor DFrame."""
    if isinstance(node, pd.DataFrame):
        return node
    slots = _slots(node)
    # SummarizedExperiment@assays@data is a SimpleList of matrices, not a DFrame
    if (
        not slots
        or "listData" not in slots
        or _r_class(node) in ("SimpleList", "Assays", "SimpleAssays", "GRanges")
    ):
        return None
    columns = _slots(slots["listData"]) or {}
    expected_len = slots.get("nrows")
    n_rows = int(np.asarray(expected_len).item()) if expected_len is not None else None
    cols: dict[str, Any] = {}
    for k, v in columns.items():
        arr = np.asarray(v)
        if arr.ndim == 1 and (n_rows is None or len(arr) == n_rows):
            cols[str(k)] = arr
    if not cols:
        return None
    try:
        frame = pd.DataFrame(cols)
    except (ValueError, TypeError):
        return None
    labels = _labels(slots.get("rownames"), len(frame))
    if labels:
        frame.index = pd.Index(labels)
    return frame


def _find_metadata(
    root: Any, n: int | None, tokens: tuple[str, ...]
) -> pd.DataFrame | None:
    """
    Find the metadata table that describes n rows. Prefer conventional names.

    With n unknown (an object deposited as annotation, read without its
    matrix) only a table under a conventional name counts.
    """
    best: tuple[int, pd.DataFrame] | None = None
    queue = deque([("", root)])
    seen: set[int] = set()

    while queue and len(seen) < _MAX_WALK_NODES:
        path, node = queue.popleft()
        if id(node) in seen:
            continue
        seen.add(id(node))

        if _r_class(node) in _SPARSE_CLASSES:
            continue

        frame = _as_frame(node)
        if frame is not None and n in (None, len(frame)) and not frame.empty:
            score = 0 if any(t in path for t in tokens) else 1
            if n is None and score:
                continue
            if best is None or score < best[0]:
                best = (score, frame)
            if score == 0:
                break

        slots = _slots(node)
        if not slots:
            continue
        for key, child in slots.items():
            if key in ("class", "factors", "Dimnames", "listData"):
                continue
            queue.append((f"{path}/{key}".lower(), child))

    return best[1] if best else None


def _extract_r_spatial_coords(root: Any, obs: pd.DataFrame) -> pd.DataFrame:
    """
    Extract spatial coordinates from SpatialExperiment or Seurat S4 slots onto `obs`.

    Supports `SpatialExperiment@int_colData$spatialCoords` and Seurat `@images`
    (`VisiumV1`/`SlideSeq` `@coordinates` DataFrame and `FOV`/`VisiumV2`
    `@boundaries$centroids@coords` + `@cells`).
    """
    if obs.empty or detect_spatial_coords(obs) is not None:
        return obs
    n_obs = len(obs)
    root_slots = _slots(root) or {}

    # 1. SpatialExperiment: int_colData$spatialCoords
    icd = _slots(root_slots.get("int_colData")) or {}
    icd_list = _slots(icd.get("listData")) or {}
    sc_node = icd_list.get("spatialCoords")
    if sc_node is not None:
        arr = np.asarray(sc_node)
        if (
            arr.ndim == 2  # noqa: PLR2004
            and arr.shape[0] == n_obs
            and arr.shape[1] >= 2  # noqa: PLR2004
            and np.issubdtype(arr.dtype, np.number)
        ):
            out = obs.copy()
            cnames = None
            coords = getattr(sc_node, "coords", None)
            if coords is not None and len(sc_node.dims) == 2:  # noqa: PLR2004
                d1 = sc_node.dims[1]
                if d1 in coords and len(coords[d1]) >= 2:  # noqa: PLR2004
                    cnames = [str(v) for v in coords[d1].to_numpy()[:2]]
            col_x, col_y = (
                (cnames[0], cnames[1])
                if cnames and all(cnames)
                else ("spatial_x", "spatial_y")
            )
            out[col_x] = arr[:, 0].astype(float)
            out[col_y] = arr[:, 1].astype(float)
            return out

    # 2. Seurat @images: @coordinates or FOV/VisiumV2 @boundaries$centroids
    images = _slots(root_slots.get("images")) or {}
    if not images:
        return obs
    sx = np.full(n_obs, np.nan, dtype=float)
    sy = np.full(n_obs, np.nan, dtype=float)
    cell_idx = pd.Index(obs.index.astype(str))
    for img in images.values():
        img_slots = _slots(img) or {}
        coord_df = _as_frame(img_slots.get("coordinates"))
        if coord_df is not None and not coord_df.empty:
            pair = detect_spatial_coords(coord_df)
            num_cols = [c for c in coord_df.columns if is_numeric_dtype(coord_df[c])]
            cols2 = list(pair) if pair else num_cols[-2:] if len(num_cols) >= 2 else []  # noqa: PLR2004
            if len(cols2) == 2:  # noqa: PLR2004
                aligned = coord_df[cols2].reindex(cell_idx)
                hit = aligned[cols2[0]].notna().to_numpy() & np.isnan(sx)
                sx[hit] = pd.to_numeric(aligned[cols2[0]], errors="coerce").to_numpy()[
                    hit
                ]
                sy[hit] = pd.to_numeric(aligned[cols2[1]], errors="coerce").to_numpy()[
                    hit
                ]
                continue
        bounds = _slots(img_slots.get("boundaries")) or {}
        cent = _slots(bounds.get("centroids")) or {}
        c_arr = cent.get("coords")
        if c_arr is not None:
            arr = np.asarray(c_arr)
            c_cells = (
                _labels(cent.get("cells"), arr.shape[0])
                if arr.ndim == 2  # noqa: PLR2004
                else None
            )
            if (
                c_cells is not None
                and arr.ndim == 2  # noqa: PLR2004
                and arr.shape[1] >= 2  # noqa: PLR2004
            ):
                df_c = pd.DataFrame(
                    {"x": arr[:, 0], "y": arr[:, 1]}, index=pd.Index(c_cells)
                ).reindex(cell_idx)
                hit = df_c["x"].notna().to_numpy() & np.isnan(sx)
                sx[hit] = df_c["x"].to_numpy(dtype=float)[hit]
                sy[hit] = df_c["y"].to_numpy(dtype=float)[hit]
    if np.isfinite(sx).any() and np.isfinite(sy).any():
        out = obs.copy()
        out["spatial_x"] = sx
        out["spatial_y"] = sy
        return out
    return obs


def _attach(labels: list[str], meta: pd.DataFrame | None, axis: str) -> pd.DataFrame:
    """Metadata frame aligned to labels when possible."""
    index = pd.Index(labels, name=axis)
    if meta is None:
        return pd.DataFrame(index=index)
    if len(meta) == len(index) and not meta.index.equals(index):
        # R keeps labels and metadata in matrix column order when names disagree
        meta = meta.set_axis(index)
    out = meta.reindex(index)
    logger.info("attached %d %s metadata column(s): %s", out.shape[1], axis, list(out))
    return out


def _meta_column(meta: pd.DataFrame | None, *names: str) -> pd.Series | None:
    if meta is None:
        return None
    for c in names:
        if c in meta:
            return meta[c]
    # preserve meta.index for unnamed assays whose colData rownames are the cells
    return pd.Series(meta.index, index=meta.index) if not meta.empty else None


def _gene_cell_names(
    dimnames: Any,
    ancestors: tuple[Any, ...],
    shape: tuple[int, int],
    obs_meta: pd.DataFrame | None,
    var_meta: pd.DataFrame | None,
) -> tuple[list[str], list[str]]:
    """Gene and cell names of a (genes x cells) matrix, from dimnames or metadata."""
    genes = _axis_names(
        dimnames,
        0,
        ancestors,
        "features",
        shape[0],
        "gene",
        _meta_column(var_meta, "ID", "gene_id", "Symbol", "symbol"),
    )
    cells = _axis_names(
        dimnames,
        1,
        ancestors,
        "cells",
        shape[1],
        "cell",
        _meta_column(obs_meta, "Barcode", "barcode"),
    )
    return genes, cells


def _dense_array_and_names(
    node: Any,
    ancestors: tuple[Any, ...],
    obs_meta: pd.DataFrame | None,
    var_meta: pd.DataFrame | None,
) -> tuple[np.ndarray, list[str], list[str]] | None:
    """Extract (genes x cells, genes, cells) from a dense R matrix or dgeMatrix."""
    if _r_class(node) in _DENSE_S4_CLASSES:
        slots = _slots(node) or {}
        try:
            n_genes, n_cells = (int(d) for d in slots["Dim"])
            arr = np.asarray(slots["x"], dtype=np.float32).reshape(
                (n_genes, n_cells), order="F"
            )
        except (KeyError, ValueError, TypeError):
            return None
        dimnames = slots.get("Dimnames")
    elif _is_dataarray(node):
        arr = np.asarray(node, dtype=np.float32)
        n_genes, n_cells = arr.shape
        dims = node.dims
        c0 = node.coords[dims[0]].to_numpy() if dims[0] in node.coords else None
        c1 = node.coords[dims[1]].to_numpy() if dims[1] in node.coords else None
        dimnames = [c0, c1]
    elif isinstance(node, np.ndarray) and node.ndim == 2:  # noqa: PLR2004
        arr = node.astype(np.float32, copy=False)
        n_genes, n_cells = arr.shape
        dimnames = None
    else:
        return None

    genes, cells = _gene_cell_names(
        dimnames, ancestors, (n_genes, n_cells), obs_meta, var_meta
    )
    return arr, genes, cells


def _dense_to_obs_by_var(arr: np.ndarray, *, transpose: bool) -> Any:
    """Convert a dense R matrix to (obs x var), CSR when large and sparse."""
    nr, nc = arr.shape
    if nr * nc >= _SPARSE_AUTO_ELEMENTS:
        try:
            sparse = _require("scipy.sparse")
        except ImportError:
            sparse = None
        if sparse is not None:
            flat = arr.ravel(order="K")
            sample = flat[:: max(1, flat.size // 10_000)]
            if int(np.count_nonzero(sample)) <= int(sample.size) // 2:
                return _dense_blocks_to_csr(
                    lambda rows, cols: arr[rows, cols].astype(np.float32, copy=False),
                    (nr, nc),
                    transpose=transpose,
                )
    return np.ascontiguousarray(arr.T if transpose else arr, dtype=np.float32)


def _frame_as_counts(
    frame: pd.DataFrame,
) -> tuple[Any, pd.DataFrame, pd.DataFrame] | None:
    """Read a counts data.frame saved directly in an .rds or .RData."""
    df = frame
    # when column 0 holds gene IDs and the index is 1..N, promote column 0 to index
    default_idx = (["1", "2", "3"][: len(df)], ["0", "1", "2"][: len(df)])
    if (
        df.shape[1] >= 2  # noqa: PLR2004
        and not is_numeric_dtype(df.dtypes.iloc[0])
        and list(df.index.astype(str)[:3]) in default_idx
    ):
        ids = df.iloc[:, 0].astype(str)
        df = df.iloc[:, 1:].set_axis(ids, axis=0)

    ann = _annotation_columns(df)
    var_extra = df[ann] if ann else pd.DataFrame(index=df.index.astype(str))
    counts = df.drop(columns=ann) if ann else df
    if counts.empty or counts.shape[1] == 0:
        return None

    rows = pd.Index(counts.index.astype(str))
    cols = pd.Index(counts.columns.astype(str))
    if mostly_barcodes(rows) and not mostly_barcodes(cols):
        obs = var_extra.set_axis(rows)
        x_arr = _dense_to_obs_by_var(
            counts.to_numpy(dtype=np.float32, copy=False), transpose=False
        )
        return x_arr, obs, pd.DataFrame(index=cols)
    x_arr = _dense_to_obs_by_var(
        counts.to_numpy(dtype=np.float32, copy=False), transpose=True
    )
    return (
        x_arr,
        pd.DataFrame(index=cols),
        var_extra.set_axis(rows),
    )


def _rds_sparse_entry(
    obj: Any,
    sparse_mats: list[tuple[str, Any, tuple[Any, ...]]],
    path: Path,
    assay: str | None,
) -> tuple[Any, pd.DataFrame, pd.DataFrame] | None:
    chosen, node, ancestors = min(sparse_mats, key=lambda pn: _layer_rank(pn[0], assay))
    v5 = _v5_counts(sparse_mats, chosen)
    if v5 is not None:
        m, genes, cells = v5
        n_genes, n_cells = m.shape
        obs_meta = _find_metadata(obj, n_cells, _OBS_META_TOKENS)
        var_meta = _find_metadata(obj, n_genes, _VAR_META_TOKENS)
    else:
        slots = _slots(node) or {}
        cls = _r_class(node)
        try:
            n_genes, n_cells = (int(d) for d in slots["Dim"])
            m = _sparse_to_csc(cls, slots, (n_genes, n_cells))
        except (KeyError, ValueError, TypeError) as e:
            logger.debug("unusable sparse slots in %s (%s); trying R", path.name, e)
            return None

        obs_meta = _find_metadata(obj, n_cells, _OBS_META_TOKENS)
        var_meta = _find_metadata(obj, n_genes, _VAR_META_TOKENS)
        dimnames = slots.get("Dimnames")
        genes, cells = _gene_cell_names(
            dimnames, ancestors, (n_genes, n_cells), obs_meta, var_meta
        )
        if (
            not ancestors
            and mostly_barcodes(pd.Index(genes))
            and not mostly_barcodes(pd.Index(cells))
        ):
            m = m.T.tocsc()
            genes, cells = cells, genes
            obs_meta, var_meta = var_meta, obs_meta

    logger.info(
        "%s: read %s at %s without R (%d obs x %d features)",
        path.name,
        _r_class(node),
        chosen or "/",
        len(cells),
        len(genes),
    )
    return (
        m.T.tocsr(),
        _extract_r_spatial_coords(obj, _attach(cells, obs_meta, "barcode")),
        _attach(genes, var_meta, "gene"),
    )


def _rds_via_rdata(
    path: Path, assay: str | None = "rna"
) -> tuple[Any, pd.DataFrame, pd.DataFrame] | None:
    """Extract counts from an .rds, .rda, or .RData with no R installed."""
    try:
        rdata = importlib.import_module("rdata")
    except ImportError:
        return None

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            obj = rdata.conversion.convert(rdata.parser.parse_file(path))
    except Exception as e:
        logger.debug("rdata could not parse %s (%s); trying R", path.name, e)
        return None

    sparse_mats, dense_mats, frames = _find_matrices(obj)

    if sparse_mats:
        return _rds_sparse_entry(obj, sparse_mats, path, assay)

    if dense_mats:
        # among equal layer ranks, prefer the largest matrix over small auxiliary arrays
        chosen, node, ancestors = min(
            dense_mats,
            key=lambda pn: (
                *_layer_rank(pn[0], assay),
                -np.asarray(pn[1]).size if not _r_class(pn[1]) else 0,
            ),
        )
        shape = (
            tuple(int(d) for d in (_slots(node) or {})["Dim"])
            if _r_class(node) in _DENSE_S4_CLASSES
            else np.asarray(node).shape
        )
        n_genes, n_cells = shape
        obs_meta = _find_metadata(obj, n_cells, _OBS_META_TOKENS)
        var_meta = _find_metadata(obj, n_genes, _VAR_META_TOKENS)
        extracted = _dense_array_and_names(node, ancestors, obs_meta, var_meta)
        if extracted is not None:
            arr, genes, cells = extracted
            if (
                len(ancestors) <= 1
                and mostly_barcodes(pd.Index(genes))
                and not mostly_barcodes(pd.Index(cells))
            ):
                x_out = _dense_to_obs_by_var(arr, transpose=False)
                genes, cells = cells, genes
                obs_meta = _find_metadata(obj, len(cells), _OBS_META_TOKENS)
                var_meta = _find_metadata(obj, len(genes), _VAR_META_TOKENS)
            else:
                x_out = _dense_to_obs_by_var(arr, transpose=True)
            logger.info(
                "%s: read dense matrix at %s without R (%d obs x %d features)",
                path.name,
                chosen or "/",
                len(cells),
                len(genes),
            )
            return (
                x_out,
                _extract_r_spatial_coords(obj, _attach(cells, obs_meta, "barcode")),
                _attach(genes, var_meta, "gene"),
            )

    # bare data.frame (or workspace with a counts data.frame + optional metadata)
    count_frames = [
        (p, f)
        for p, f in frames
        if not any(t in p for t in (*_OBS_META_TOKENS, *_VAR_META_TOKENS))
    ]
    if count_frames:
        chosen, best_df = max(count_frames, key=lambda pf: pf[1].size)
        parsed = _frame_as_counts(best_df)
        if parsed is not None:
            x_df, obs_df, var_df = parsed
            other_meta = next(
                (f for p, f in frames if f is not best_df and len(f) == len(obs_df)),
                None,
            )
            if other_meta is not None and obs_df.shape[1] == 0:
                obs_df = _attach(list(obs_df.index), other_meta, "barcode")
            logger.info(
                "%s: read data.frame at %s without R (%d obs x %d features)",
                path.name,
                chosen or "/",
                len(obs_df),
                len(var_df),
            )
            return x_df, obs_df, var_df

    logger.debug("no readable matrix found in %s; trying R", path.name)
    return None


def read_rds(
    path: Path, assay: str | None = "rna"
) -> tuple[Any, pd.DataFrame, pd.DataFrame]:
    """Read an .rds, .rda, or .RData counts object into (obs x var, obs, var)."""
    path = _gunzip_beside(path)

    direct = _rds_via_rdata(path, assay)
    if direct is not None:
        return direct

    rscript = shutil.which("Rscript")
    if rscript is None:
        msg = (
            f"could not read {path.name}. Install the 'counts' extra for the "
            "pure-Python reader (uv add 'seqout[counts]'), or put R on PATH "
            "with the package that wrote the object."
        )
        raise RuntimeError(msg)

    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "export.R"
        script.write_text(_RDS_EXPORT_R)
        proc = subprocess.run(  # noqa: S603
            [rscript, "--vanilla", str(script), str(path), tmp],
            capture_output=True,
            text=True,
            check=False,
        )
        mtx = Path(tmp) / "matrix.mtx"
        if proc.returncode != 0 or not mtx.exists():
            detail = (proc.stderr or proc.stdout).strip().splitlines()
            msg = (
                f"R could not export counts from {path.name}: "
                f"{detail[-1] if detail else 'no output'}"
            )
            raise ValueError(msg)

        logger.info("%s: unwrapped R class %s", path.name, proc.stdout.strip())
        x, obs, var = read_10x_mtx(
            mtx,
            Path(tmp) / "barcodes.tsv",
            Path(tmp) / "features.tsv",
            feature_type=None,  # r-exported matrices lack a 10x feature_type column
        )
        obs = _attach(list(obs.index), _read_meta_tsv(Path(tmp) / "obs.tsv"), "barcode")
        var = _attach(list(var.index), _read_meta_tsv(Path(tmp) / "var.tsv"), "gene")
        return x, obs, var


def _read_meta_tsv(path: Path) -> pd.DataFrame | None:
    """Read a metadata table R dumped beside the matrix, if it wrote one."""
    return read_metadata(path) if path.exists() else None
