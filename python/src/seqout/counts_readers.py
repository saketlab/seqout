"""
Format readers for counts matrices.

Readers return (X, obs, var), with X as obs x var for AnnData.
"""

from __future__ import annotations

import contextlib
import csv
import io
import logging
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

import numpy as np
import pandas as pd
from pandas.api.types import is_numeric_dtype

from seqout.counts_io import (
    _compression,
    _first_column,
    _gunzip_beside,
    _open,
    _read_rows,
    _sniff_delim,
)
from seqout.counts_model import mostly, mostly_barcodes
from seqout.counts_names import (
    CELL_ID_HEADERS,
    LONG_ID_RE,
    _require,
    modality_in,
    modality_rank,
)

logger = logging.getLogger(__name__)


def _keep_feature_type(m: Any, var: pd.DataFrame, feature_type: str | None) -> Any:
    """
    Drop rows outside the requested 10x feature type.

    Return unchanged when no feature_type column or no subset exists.
    """
    if not feature_type or "feature_type" not in var.columns:
        return m, var
    keep = var["feature_type"] == feature_type
    if not keep.any() or keep.all():
        return m, var
    logger.info("keeping %d/%d %s features", keep.sum(), len(var), feature_type)
    return m[:, keep.to_numpy()], var[keep]


def _drop_label_headers(
    shape: tuple[int, int],
    barcodes: list[str],
    features: list[list[str]],
    name: str,
) -> tuple[list[str], list[list[str]]]:
    """
    Drop a header row from the barcode/feature lists when one is present.

    Chooses the combination whose lengths match the matrix, in either
    orientation.
    """
    for drop_bc in (False, True):
        for drop_ft in (False, True):
            bc = barcodes[1:] if drop_bc else barcodes
            ft = features[1:] if drop_ft else features
            if shape in ((len(ft), len(bc)), (len(bc), len(ft))):
                if drop_bc or drop_ft:
                    logger.info(
                        "%s: dropped a header row from %s",
                        name,
                        " and ".join(
                            n
                            for n, d in (("barcodes", drop_bc), ("features", drop_ft))
                            if d
                        ),
                    )
                return bc, ft
    return barcodes, features


def is_matrix_market(path: Path) -> bool:
    """Whether a file is MatrixMarket, whatever its name says."""
    with _open(path) as f:
        return f.readline().startswith("%%MatrixMarket")


def pick_by_length(
    mtx: Path, barcodes: list[Path], features: list[Path]
) -> tuple[Path, Path]:
    """Choose the barcode and feature files that have the lengths of a matrix."""
    with _open(mtx) as f:
        shape = next(line for line in f if not line.startswith("%")).split()[:2]
    lengths = {p: sum(1 for _ in _open(p)) for p in (*barcodes, *features)}
    # the matrix and its transpose, each with or without a header row
    for n_features, n_cells in (
        (int(shape[0]), int(shape[1])),
        (int(shape[1]), int(shape[0])),
    ):
        cells = [p for p in barcodes if lengths[p] in (n_cells, n_cells + 1)]
        genes = [p for p in features if lengths[p] in (n_features, n_features + 1)]
        if len(cells) == 1 and genes:
            return cells[0], genes[0]
    msg = (
        f"{mtx.name}: matrix {shape} has no one barcode file and feature file "
        f"of its lengths among {sorted(p.name for p in lengths)}"
    )
    raise ValueError(msg)


def _is_bed(rows: list[list[str]]) -> bool:
    """Whether feature rows are BED intervals: chrom, start, end."""
    return all(
        len(r) >= 3 and r[1].isdigit() and r[2].isdigit()  # noqa: PLR2004
        for r in rows[:5]
    )


def _mmread(sio: Any, source: Any) -> Any:
    """Read MatrixMarket without scipy's spmatrix deprecation warning."""
    try:
        return sio.mmread(source, spmatrix=False)
    except TypeError:
        return sio.mmread(source)


def read_10x_mtx(
    mtx: Path,
    barcodes: Path,
    features: Path,
    *,
    feature_type: str | None = "Gene Expression",
) -> tuple[Any, pd.DataFrame, pd.DataFrame]:
    """Read a 10x MatrixMarket triplet into (cells x genes, obs, var)."""
    sio = _require("scipy.io")
    sparse = _require("scipy.sparse")

    # a decompressed stream keeps scipy.io.mmread off stdlib gzip
    if _compression(mtx) is not None:
        with _open(mtx, "rb") as fh:
            coo = _mmread(sio, fh)
    else:
        coo = _mmread(sio, str(mtx))

    bc = _first_column(barcodes)
    feat_rows = _read_rows(features)

    bc, feat_rows = _drop_label_headers(coo.shape, bc, feat_rows, mtx.name)
    if _is_bed(feat_rows):
        # a peak is named as 10x names it in an h5
        feat_rows = [[f"{r[0]}:{r[1]}-{r[2]}"] for r in feat_rows]

    feat_cols = ["gene_id", "gene_name", "feature_type"][: len(feat_rows[0])]
    var = pd.DataFrame(feat_rows, columns=feat_cols)
    var.index = var.get("gene_id", pd.Series(range(len(var)))).astype(str)
    obs = pd.DataFrame(index=pd.Index(bc, name="barcode"))

    # MatrixMarket convention is genes x cells. GEO submissions also use the transpose
    row, col, shape = coo.row, coo.col, coo.shape
    data = coo.data.astype(np.float32, copy=False)
    del coo  # the float64 COO buffer stays resident while CSR allocates
    if shape == (len(var), len(obs)):
        m = sparse.csr_matrix((data, (col, row)), shape=(len(obs), len(var)))
    elif shape == (len(obs), len(var)):
        m = sparse.csr_matrix((data, (row, col)), shape=shape)
    else:
        msg = (
            f"{mtx.name}: matrix {shape} matches neither "
            f"{len(var)} features x {len(obs)} barcodes nor its transpose"
        )
        raise ValueError(msg)

    m, var = _keep_feature_type(m, var, feature_type)
    return m, obs, var


def read_10x_h5(
    path: Path, *, feature_type: str | None = "Gene Expression"
) -> tuple[Any, pd.DataFrame, pd.DataFrame]:
    """Read CellRanger .h5 layouts into (cells x genes, obs, var)."""
    h5py = _require("h5py")
    sparse = _require("scipy.sparse")

    with h5py.File(_gunzip_beside(path), "r") as f:
        # CellRanger v2 uses per-genome groups, v3 uses /matrix. Root sets sort first
        if "matrix" in f:
            grp = f["matrix"]
        else:
            groups = [k for k in f if isinstance(f[k], h5py.Group)]
            if not groups:
                msg = f"{path.name}: no matrix group in the .h5"
                raise ValueError(msg)
            grp = f[groups[0]]

        bc_node = grp.get("barcodes")
        if "shape" in grp:
            n_genes, n_cells = (int(x) for x in grp["shape"][:])
        else:
            # CSC indptr is one longer than columns. Max index + 1 gives feature rows
            n_cells = len(grp["indptr"]) - 1 if bc_node is None else len(bc_node)
            n_genes = int(grp["indices"][:].max()) + 1 if len(grp["indices"]) else 0
            logger.info(
                "%s: no /shape dataset, inferred %d genes x %d cells",
                path.name,
                n_genes,
                n_cells,
            )

        m = sparse.csc_matrix(
            (grp["data"][:], grp["indices"].astype(np.int32)[:], grp["indptr"][:]),
            shape=(n_genes, n_cells),
        ).T.tocsr()

        bc = [b.decode() if isinstance(b, bytes) else b for b in grp["barcodes"][:]]

        def _col(*names: str) -> list[str] | None:
            for n in names:
                feats = grp.get("features")
                node = feats[n] if feats is not None and n in feats else grp.get(n)
                if node is not None:
                    return [
                        v.decode() if isinstance(v, bytes) else str(v) for v in node[:]
                    ]
            return None

        ids = _col("id", "genes") or [str(i) for i in range(n_genes)]
        names = _col("name", "gene_names") or ids
        ftypes = _col("feature_type")

    var = pd.DataFrame({"gene_id": ids, "gene_name": names}, index=pd.Index(ids))
    if ftypes:
        var["feature_type"] = ftypes
    obs = pd.DataFrame(index=pd.Index(bc, name="barcode"))

    m, var = _keep_feature_type(m, var, feature_type)
    return m, obs, var


_H5_CHUNK_ROWS = 4096
# a slab is rows by every column, so wide datasets take fewer rows
_H5_SLAB_ELEMENTS = 64_000_000
_SPARSE_AUTO_ELEMENTS = 250_000


def _make_unique(labels: Iterable[str]) -> list[str]:
    """Suffix each repeat of a label with .1, .2, ... in order of appearance."""
    seen: dict[str, int] = {}
    out = []
    for label in labels:
        count = seen.get(label, 0)
        out.append(label if count == 0 else f"{label}.{count}")
        seen[label] = count + 1
    return out


def _dense_h5_is_sparse(ds: Any) -> bool:
    """Whether a 2D HDF5 dense dataset is large and mostly zeros."""
    if getattr(ds, "ndim", 0) != 2 or ds.size < _SPARSE_AUTO_ELEMENTS:  # noqa: PLR2004
        return False
    r = min(int(ds.shape[0]), 256)
    c = min(int(ds.shape[1]), 256)
    probe = ds[:r, :c]
    return int(np.count_nonzero(probe)) <= int(probe.size) // 2


def _stream_h5_dense_to_csr(ds: Any, *, transpose: bool = False) -> Any:
    """Stream a 2D HDF5 dataset into float32 CSR without full dense allocation."""
    sparse = _require("scipy.sparse")
    n0, n1 = (int(x) for x in ds.shape)
    if n0 == 0 or n1 == 0:
        shape = (n1, n0) if transpose else (n0, n1)
        return sparse.csr_matrix(shape, dtype=np.float32)
    step = max(1, min(_H5_CHUNK_ROWS, _H5_SLAB_ELEMENTS // n1))
    blocks = [
        sparse.csr_matrix(ds[i : i + step, :].astype(np.float32, copy=False))
        for i in range(0, n0, step)
    ]
    stacked = blocks[0] if len(blocks) == 1 else sparse.vstack(blocks, format="csr")
    del blocks
    # stack a (genes, cells) dataset by gene, then turn it
    return stacked.T.tocsr() if transpose else stacked


def _h5_is_integer_counts(node: Any) -> bool:
    """Probe the leading entries of an HDF5 matrix node for non-negative integers."""
    h5py = _require("h5py")
    try:
        if isinstance(node, h5py.Group):
            if "data" not in node:
                return False
            ds = node["data"]
            if ds.shape[0] == 0:
                return True
            v = np.asarray(ds[: min(256, int(ds.shape[0]))], dtype=np.float64)
        elif isinstance(node, h5py.Dataset) and len(node.shape) == 2:  # noqa: PLR2004
            if 0 in node.shape:
                return True
            s0, s1 = min(16, int(node.shape[0])), min(16, int(node.shape[1]))
            v = np.asarray(node[:s0, :s1], dtype=np.float64).ravel()
        else:
            return False
    except Exception:
        return False
    return bool(
        v.size > 0 and not np.isnan(v).any() and np.all((v >= 0) & (v == np.floor(v)))
    )


def _select_ad_counts_nodes(grp: Any) -> tuple[Any, Any]:
    """Choose (x_node, var_node). Prefer integer layers/raw counts over float /X."""
    h5py = _require("h5py")
    x_node = grp["X"]
    var_node = grp.get("var")
    if _h5_is_integer_counts(x_node):
        return x_node, var_node
    layers = grp.get("layers")
    if isinstance(layers, h5py.Group):
        for lnm in ("counts", "raw_counts"):
            if lnm in layers and _h5_is_integer_counts(layers[lnm]):
                return layers[lnm], var_node
    raw_grp = grp.get("raw")
    if (
        isinstance(raw_grp, h5py.Group)
        and "X" in raw_grp
        and "var" in raw_grp
        and _h5_is_integer_counts(raw_grp["X"])
    ):
        return raw_grp["X"], raw_grp["var"]
    return x_node, var_node


def _read_ad_elem(node: Any) -> Any:
    ad = _require("anndata")
    h5py = _require("h5py")
    reader = getattr(ad, "io", None) or getattr(ad, "experimental", None)
    if not isinstance(node, h5py.Group) or "X" not in node:
        return reader.read_elem(node)
    x_node, var_node = _select_ad_counts_nodes(node)
    if isinstance(x_node, h5py.Dataset) and _dense_h5_is_sparse(x_node):
        x_mat = _stream_h5_dense_to_csr(x_node, transpose=False)
    else:
        x_mat = reader.read_elem(x_node)
    obs = reader.read_elem(node["obs"]) if "obs" in node else pd.DataFrame()
    var = reader.read_elem(var_node) if var_node is not None else pd.DataFrame()
    a = ad.AnnData(X=x_mat, obs=obs, var=var)
    obsm_grp = node.get("obsm")
    if isinstance(obsm_grp, h5py.Group) and "spatial" in obsm_grp:
        with contextlib.suppress(Exception):
            sp = reader.read_elem(obsm_grp["spatial"])
            arr = (
                sp.iloc[:, :2].to_numpy()
                if isinstance(sp, pd.DataFrame)
                else np.asarray(sp)
            )
            if arr.ndim == 2 and arr.shape[0] == len(obs) and arr.shape[1] >= 2:  # noqa: PLR2004
                a.obsm["spatial"] = arr[:, :2].astype(float, copy=False)
    uns_grp = node.get("uns")
    if isinstance(uns_grp, h5py.Group) and "spatial" in uns_grp:
        with contextlib.suppress(Exception):
            a.uns["spatial"] = reader.read_elem(uns_grp["spatial"])
    return a


def read_h5ad(path: Path) -> Any:
    """Read .h5ad counts as AnnData (obs x var). Load only X/counts, obs and var."""
    h5py = _require("h5py")
    _require("anndata")
    unpacked = _gunzip_beside(path)
    with h5py.File(unpacked, "r") as f:
        return _read_ad_elem(f)


_H5MU_ALIASES = {
    "prot": "adt",
    "protein": "adt",
    "proteins": "adt",
    "citeseq": "adt",
    "gex": "rna",
    "gene_expression": "rna",
    "peaks": "atac",
    "chromatin": "atac",
    "hashtag": "hto",
    "multiplexing": "hto",
}


def _h5mu_modality(name: str) -> str:
    low = name.strip().lower()
    return _H5MU_ALIASES.get(low) or modality_in(low) or low


def _h5mu_keys(f: Any, path: Path) -> list[str]:
    h5py = _require("h5py")
    if "mod" not in f or not isinstance(f["mod"], h5py.Group):
        msg = f"{path.name}: no /mod group in .h5mu"
        raise ValueError(msg)
    mod_grp = f["mod"]
    order_attr = mod_grp.attrs.get("mod-order")
    keys = (
        [
            k.decode() if isinstance(k, bytes) else str(k)
            for k in order_attr
            if (k.decode() if isinstance(k, bytes) else str(k)) in mod_grp
        ]
        if order_attr is not None
        else []
    )
    for k in mod_grp:
        if k not in keys and isinstance(mod_grp[k], h5py.Group):
            keys.append(k)
    if not keys:
        msg = f"{path.name}: /mod holds no modalities"
        raise ValueError(msg)
    return keys


def _merge_h5mu_global_obs(a: Any, global_obs: Any, mod_key: str) -> None:
    if not isinstance(global_obs, pd.DataFrame) or global_obs.empty:
        return
    prefix = f"{mod_key}:"
    renamed = {
        c: c.removeprefix(prefix)
        for c in global_obs.columns
        if str(c).startswith(prefix)
    }
    extra_df = global_obs.rename(columns=renamed)
    new_cols = [c for c in extra_df.columns if c not in a.obs.columns]
    if new_cols:
        a.obs = a.obs.join(extra_df[new_cols], how="left")


def _h5mu_names(keys: list[str]) -> list[tuple[str, str]]:
    """Pair each /mod key with its canonical modality, or itself when taken."""
    seen: set[str] = set()
    named: list[tuple[str, str]] = []
    for k in keys:
        canon = _h5mu_modality(k)
        name = canon if canon not in seen else k
        seen.add(name)
        named.append((name, k))
    return named


def _h5mu_global_obs(f: Any) -> Any:
    """Read the file-level /obs of a .h5mu, or None when it has none."""
    h5py = _require("h5py")
    if "obs" in f and isinstance(f["obs"], (h5py.Group, h5py.Dataset)):
        return _read_ad_elem(f["obs"])
    return None


def read_h5mu_modalities(path: Path) -> dict[str, Any]:
    """Read every modality in a MuData .h5mu into {modality: AnnData}."""
    h5py = _require("h5py")
    _require("anndata")

    out: dict[str, Any] = {}
    with h5py.File(_gunzip_beside(path), "r") as f:
        keys = _h5mu_keys(f, path)
        mod_grp = f["mod"]
        global_obs = _h5mu_global_obs(f)
        for name, k in _h5mu_names(keys):
            a = _read_ad_elem(mod_grp[k])
            _merge_h5mu_global_obs(a, global_obs, k)
            out[name] = a
    return out


def read_h5mu(
    path: Path, *, assay: str | None = "rna"
) -> tuple[Any, pd.DataFrame, pd.DataFrame]:
    """Read only the preferred modality of a MuData .h5mu into (obs x var, obs, var)."""
    h5py = _require("h5py")
    _require("anndata")

    with h5py.File(_gunzip_beside(path), "r") as f:
        keys = _h5mu_keys(f, path)
        key_by_canon = dict(_h5mu_names(keys))
        chosen_canon = min(
            key_by_canon,
            key=lambda k: (
                0
                if assay and k == assay
                else (1 if assay is None else modality_rank(k, assay) + 1)
            ),
        )
        chosen_key = key_by_canon[chosen_canon]
        global_obs = _h5mu_global_obs(f)
        a = _read_ad_elem(f["mod"][chosen_key])
        _merge_h5mu_global_obs(a, global_obs, chosen_key)
    return a.X, a.obs, a.var


_LOOM_CELL_KEYS = (
    "cellid",
    "cell_id",
    "obs_names",
    "cell_names",
    "barcode",
    "barcodes",
    "cell",
    "cells",
)
_LOOM_GENE_KEYS = (
    "gene",
    "genes",
    "gene_names",
    "var_names",
    "gene_id",
    "symbol",
    "accession",
    "name",
)


def _decode_1d(arr: np.ndarray) -> np.ndarray:
    if arr.dtype.kind == "S":
        return np.char.decode(arr, "utf-8", errors="replace")
    if arr.dtype.kind == "O":
        return np.array(
            [v.decode("utf-8", "replace") if isinstance(v, bytes) else v for v in arr]
        )
    return arr


def _loom_attrs(
    grp: Any, n: int, id_keys: tuple[str, ...], fallback_prefix: str
) -> pd.DataFrame:
    cols: dict[str, np.ndarray] = {}
    if grp is not None:
        for k in grp:
            ds = grp[k]
            if hasattr(ds, "shape") and ds.shape == (n,):
                raw = ds[:]
                if raw.dtype.names:
                    for fname in raw.dtype.names:
                        sub = raw[fname]
                        if sub.shape == (n,):
                            cols[f"{k}_{fname}"] = _decode_1d(sub)
                else:
                    cols[str(k)] = _decode_1d(raw)
    by_low = {k.strip().lower(): k for k in cols}
    id_col = next((by_low[k] for k in id_keys if k in by_low), None)
    if id_col is None:
        id_col = next(
            (k for k, v in cols.items() if v.dtype.kind in ("U", "O")),
            None,
        )
    if id_col is not None:
        raw_ids = [str(v) for v in cols.pop(id_col)]
    else:
        raw_ids = [f"{fallback_prefix}{i + 1}" for i in range(n)]
    return pd.DataFrame(cols, index=pd.Index(_make_unique(raw_ids)))


def read_loom(path: Path) -> tuple[Any, pd.DataFrame, pd.DataFrame]:
    """Read a .loom HDF5 file (/matrix: genes x cells) as (cells x genes, obs, var)."""
    h5py = _require("h5py")
    _require("scipy.sparse")

    with h5py.File(_gunzip_beside(path), "r") as f:
        if "matrix" not in f:
            if "X" in f:
                a = read_h5ad(path)
                return a.X, a.obs, a.var
            msg = f"{path.name}: no /matrix dataset in .loom"
            raise ValueError(msg)
        mat = f["matrix"]
        d0, d1 = (int(x) for x in mat.shape)
        col_grp = f.get("col_attrs")
        row_grp = f.get("row_attrs")
        n_cells_attr = None
        if col_grp is not None and len(col_grp):
            first_ds = col_grp[next(iter(col_grp))]
            if getattr(first_ds, "ndim", 0) >= 1:
                n_cells_attr = int(first_ds.shape[0])
        # Standard Loom stores (n_genes, n_cells). Verify against col_attrs
        cells_first = (
            n_cells_attr is not None and d0 == n_cells_attr and d1 != n_cells_attr
        )
        m = _stream_h5_dense_to_csr(mat, transpose=not cells_first)
        n_cells, n_genes = m.shape
        obs = _loom_attrs(col_grp, n_cells, _LOOM_CELL_KEYS, "cell")
        var = _loom_attrs(row_grp, n_genes, _LOOM_GENE_KEYS, "gene")
    obs.index.name = "barcode"
    return m, obs, var


def _tag_section(lines: list[str], tag: str, *, drop_blank: bool) -> list[str]:
    """Lines between <tag> and </tag>, or none when either marker is missing."""
    try:
        start = lines.index(f"<{tag}>")
        end = lines.index(f"</{tag}>")
    except ValueError:
        return []
    body = lines[start + 1 : end]
    return [row for row in body if row] if drop_blank else body


def _tag_attrs(rows: list[str], prefix: str, *, strip_quotes: bool) -> dict[str, Any]:
    """Key,value rows of one section as {prefix + key: value}."""
    out_attrs: dict[str, Any] = {}
    for row in csv.reader(rows):
        if not row or not row[0]:
            continue
        val = ",".join(row[1:]) if len(row) > 1 else None
        if val is not None and strip_quotes:
            val = val.strip('"')
        out_attrs[f"{prefix}{row[0]}"] = val
    return out_attrs


def _drop_extensions(name: str, suffixes: tuple[str, ...]) -> str:
    """Strip each suffix in turn, case-insensitively."""
    for suf in suffixes:
        if name.lower().endswith(suf.lower()):
            name = name[: -len(suf)]
    return name


def _floats_in_place(meta: dict[str, Any], keys: tuple[str, ...]) -> None:
    """Turn the named attributes into floats, NaN when one does not parse."""
    for num_key in keys:
        if num_key in meta and meta[num_key] is not None:
            try:
                meta[num_key] = float(meta[num_key])
            except ValueError:
                meta[num_key] = np.nan


def _code_summary_counts(column: pd.Series, name: str) -> pd.Series:
    """Read a <Code_Summary> count column as numbers, or raise and name the file."""
    counts = pd.to_numeric(column, errors="coerce")
    if counts.isna().any():
        msg = (
            f"{name}: {int(counts.isna().sum())} non-numeric count(s) in <Code_Summary>"
        )
        raise ValueError(msg)
    return counts


def read_rcc(
    path: Path, *, label: str | None = None
) -> tuple[np.ndarray, pd.DataFrame, pd.DataFrame]:
    """
    Read a NanoString nCounter .RCC file into (1 x probes, obs, var).

    Mirrors R's `.read_rcc()`: CodeClass and Accession go to var. Sample and
    lane attributes go to obs.
    """
    with _open(path) as fh:
        lines = [line.rstrip("\r\n") for line in fh]

    def attrs(tag: str, prefix: str) -> dict[str, Any]:
        rows = _tag_section(lines, tag, drop_blank=False)
        return _tag_attrs(rows, prefix, strip_quotes=False)

    code = _tag_section(lines, "Code_Summary", drop_blank=False)
    if len(code) < 2 or not code[0].startswith("CodeClass"):  # noqa: PLR2004
        msg = f"{path.name}: no <Code_Summary> table; not an nCounter RCC file"
        raise ValueError(msg)

    tab = pd.read_csv(io.StringIO("\n".join(code)), dtype=str)
    tab.columns = [c.lower() for c in tab.columns]
    counts = _code_summary_counts(tab["count"], path.name)

    names = tab["name"].astype(str)
    dup = names.duplicated(keep=False)
    ids = np.where(dup, names + "|" + tab["codeclass"].astype(str), names)

    obs_label = _drop_extensions(
        label or path.name, (".gz", ".bz2", ".xz", ".rcc", ".RCC")
    )
    meta = {
        **attrs("Sample_Attributes", "sample_"),
        **attrs("Lane_Attributes", "lane_"),
    }
    _floats_in_place(meta, ("lane_FovCount", "lane_FovCounted", "lane_BindingDensity"))

    obs = pd.DataFrame([meta], index=pd.Index([obs_label]))
    var = pd.DataFrame(
        {
            "code_class": tab["codeclass"].to_numpy(),
            "accession": tab["accession"].to_numpy(),
        },
        index=pd.Index(ids),
    )
    x = counts.to_numpy(dtype=np.float32).reshape(1, -1)
    return x, obs, var


def read_dcc(
    path: Path, *, label: str | None = None
) -> tuple[np.ndarray, pd.DataFrame, pd.DataFrame]:
    """
    Read a NanoString GeoMx DSP .dcc file into (1 x probes, obs, var).

    Mirrors R's `.read_dcc()`: `<Code_Summary>` holds RTS/target counts and
    `<Scan_Attributes>` / `<NGS_Processing_Attributes>` populate `obs`.
    """
    with _open(path) as fh:
        lines = [line.strip() for line in fh]

    def attrs(tag: str, prefix: str) -> dict[str, Any]:
        rows = _tag_section(lines, tag, drop_blank=True)
        return _tag_attrs(rows, prefix, strip_quotes=True)

    code = _tag_section(lines, "Code_Summary", drop_blank=True)
    if not code:
        msg = f"{path.name}: no <Code_Summary> table; not a GeoMx DCC file"
        raise ValueError(msg)

    first_parts = code[0].split(",")
    has_header = len(first_parts) >= 2 and bool(  # noqa: PLR2004
        re.match(r"^(rts|target|probe|code)", first_parts[0].lower())
    )
    if has_header:
        try:
            float(first_parts[1])
            has_header = False
        except ValueError:
            pass
    tab = pd.read_csv(
        io.StringIO("\n".join(code)),
        header=0 if has_header else None,
        dtype=str,
    )
    if tab.shape[1] < 2:  # noqa: PLR2004
        msg = f"{path.name}: invalid <Code_Summary> in DCC file"
        raise ValueError(msg)
    counts = _code_summary_counts(tab.iloc[:, 1], path.name)

    raw_ids = tab.iloc[:, 0].astype(str).tolist()
    ids = _make_unique(raw_ids)

    scan_meta = attrs("Scan_Attributes", "scan_")
    ngs_meta = attrs("NGS_Processing_Attributes", "ngs_")
    obs_label = _drop_extensions(
        label or path.name, (".gz", ".bz2", ".xz", ".dcc", ".DCC")
    )
    obs_id = str(scan_meta.get("scan_ID") or obs_label)
    meta: dict[str, Any] = {**scan_meta, **ngs_meta}
    _floats_in_place(
        meta,
        (
            "ngs_Raw",
            "ngs_Trimmed",
            "ngs_Stitched",
            "ngs_Aligned",
            "ngs_umiQ30",
            "ngs_rtsQ30",
        ),
    )

    obs = pd.DataFrame([meta], index=pd.Index([obs_id]))
    var = pd.DataFrame({"rts_id": raw_ids}, index=pd.Index(ids))
    x = counts.to_numpy(dtype=np.float32).reshape(1, -1)
    return x, obs, var


# featureCounts and htseq tables put gene annotation in numeric columns beside
# the sample columns. Transposed blindly, each becomes an observation.
_VAR_COLS = frozenset(
    {
        "length",
        "genelength",
        "gene_length",
        "exonlength",
        "effective_length",
        "efflength",
        "merged_length",
        "start",
        "end",
        "start_position",
        "end_position",
        "width",
        "gc",
        "gc_content",
        # vendor (Novogene, BGI) numeric annotation
        "gene_start",
        "gene_end",
        "gene_dbxref",
        "dbxref",
        "entrezid",
        "entrez_id",
        "entrez",
    }
)

_NORM_COL_RE = re.compile(r"(^|[._ -])(fpkm|rpkm|tpm|cpm)([._ -]|$)")
_RAW_COL_RE = re.compile(r"(^|[._ -])(count|counts|readcount|reads)([._ -]|$)")


def _normalised_cols(columns: pd.Index) -> list[Any]:
    """Length-normalised columns beside raw counts in vendor tables."""
    low = [str(c).lower() for c in columns]
    norm = [bool(_NORM_COL_RE.search(s)) for s in low]
    raw = [
        bool(_RAW_COL_RE.search(s)) and not is_norm
        for s, is_norm in zip(low, norm, strict=True)
    ]
    if any(norm) and any(raw):
        return [c for c, is_norm in zip(columns, norm, strict=True) if is_norm]
    return []


# htseq-count appends its summary rows to the counts. STAR does the same in
# ReadsPerGene.out.tab. Drop summary rows to preserve library-size estimates.
_QC_ROWS = frozenset(
    {
        "no_feature",
        "ambiguous",
        "too_low_aqual",
        "not_aligned",
        "alignment_not_unique",
        "n_unmapped",
        "n_multimapping",
        "n_nofeature",
        "n_ambiguous",
    }
)


# first-column names that only a header row carries (R's .index_names)
_INDEX_NAMES = frozenset(
    {
        "key",
        "id",
        "gene",
        "genes",
        "gene_id",
        "geneid",
        "gene_ids",
        "gene_name",
        "gene_symbol",
        "symbol",
        "ensembl",
        "ensembl_id",
        "ensembl_gene_id",
        "feature",
        "feature_id",
        "name",
        "transcript_id",
        "probe",
        "probe_id",
        "id_ref",
        "",
    }
)


def _headerless(line: str, delim: str) -> bool:
    """
    Whether the first line contains counts.

    htseq-count writes a bare gene/count table. Read with an inferred header, it
    loses its first gene and labels the sample with a count.
    """
    fields = [f for f in line.rstrip("\n").split(delim) if f]
    if len(fields) < 2:  # noqa: PLR2004
        return False
    # numeric sample ids (key 0869 0872 ...) make a header look like counts
    if fields[0].strip('"').lower() in _INDEX_NAMES:
        return False
    for v in fields[1:]:
        try:
            float(v)
        except ValueError:
            return False
    return True


def _headerless_names(path: Path, n: int) -> list[str]:
    """Name the unnamed count columns after the file they came from."""
    stem = path.name.split(".")[0]
    return [stem] if n == 1 else [f"{stem}_{i + 1}" for i in range(n)]


def _annotation_columns(df: pd.DataFrame) -> list[Any]:
    """
    Feature annotation columns in a counts table.

    Text columns anywhere are annotation, since counts are numeric. A numeric
    one is annotation only within the leading block featureCounts
    writes: "GC" and "Start" are also plausible sample names further right.
    """
    out: list[Any] = []
    leading = True
    for c, dt in df.dtypes.items():
        if not is_numeric_dtype(dt):
            out.append(c)
            continue
        if leading and str(c).strip().lower() in _VAR_COLS:
            out.append(c)
            continue
        leading = False
    return out


_GRID_LABEL_RE = re.compile(r"^\d+(?:\.\d+)?x\d+(?:\.\d+)?$")
_COSMX_LABEL_RE = re.compile(r"^c_\d+_\d+_\d+$")
_ENTITY_LABEL_RE = re.compile(r"^(\d{15,}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-)")


def _cells_in_rows(rows: pd.Index, columns: pd.Index, name: str = "") -> bool:
    """Whether a table has cells in rows and genes in columns."""
    if mostly_barcodes(columns):
        return False
    low_name = name.lower()
    if (
        mostly_barcodes(rows)
        or str(rows.name).strip().lower() in CELL_ID_HEADERS
        or "cell_by_gene" in low_name
        or "exprmat" in low_name
    ):
        return True
    if mostly(rows, _GRID_LABEL_RE) or mostly(rows, _COSMX_LABEL_RE):
        return True
    head_cols = [str(c) for c in columns[:50]]
    gene_cols = bool(head_cols) and (
        sum(bool(re.match(r"^[A-Za-z]", c)) for c in head_cols) > len(head_cols) / 2
    )
    return gene_cols and mostly(rows, _ENTITY_LABEL_RE)


def _attach_grid_coords(obs: pd.DataFrame, ids: pd.Index) -> pd.DataFrame:
    if not mostly(ids, _GRID_LABEL_RE):
        return obs
    low_cols = {str(c).lower() for c in obs.columns}
    if not {"x", "y"} <= low_cols:
        parts = pd.Index(ids.astype(str)).str.split("x", n=1, expand=True)
        obs = obs.copy()
        obs["x"] = pd.to_numeric(parts.get_level_values(0), errors="coerce").to_numpy()
        obs["y"] = pd.to_numeric(parts.get_level_values(1), errors="coerce").to_numpy()
    return obs


def read_table(path: Path) -> tuple[Any, pd.DataFrame, pd.DataFrame]:
    """
    Read a delimited counts table into (obs x var, obs, var).

    GEO tables are genes x samples, so transpose. Annotation columns (gene
    symbol and featureCounts gene lengths/coordinates) move to var.
    htseq and STAR summary rows are dropped.
    """
    with _open(path) as f:
        first = f.readline()
        # BD Rhapsody and featureCounts open with "#" lines about the run
        hashed: list[str] = []
        while first.startswith("#"):
            hashed.append(first)
            first = f.readline()
        second = f.readline()
    if first.startswith("%%MatrixMarket"):
        msg = (
            f"{path.name} is a MatrixMarket file with no cell or gene names "
            "beside it; read it with scipy.io.mmread"
        )
        raise ValueError(msg)
    # Agilent FE output: TYPE row, then FEPARAMS
    if first.startswith("TYPE\t") and second.startswith("FEPARAMS\t"):
        msg = (
            f"{path.name} is Agilent Feature Extraction microarray output, not a "
            "counts table; its signal is in the gProcessedSignal column of the "
            "FEATURES block"
        )
        raise ValueError(msg)
    delim = _sniff_delim(first)
    banner = len(hashed)
    # "#gene<tab>S1<tab>S2" is the header, not a remark about the run
    if hashed and len(hashed[-1].split(delim)) == len(first.split(delim)) > 1:
        banner -= 1
        first = hashed[-1]

    header: int | None = None if _headerless(first, delim) else 0
    first_data = (
        (first if header is None else second).split(delim)[0].strip().strip('"')
    )
    col_dtype: dict[int, type[str]] | None = (
        {0: str} if LONG_ID_RE.match(first_data) else None
    )
    # the C parser needs a single-character delimiter. Inferred dtype keeps gene symbols
    with _open(path, "rb") as fh:
        # low_memory=False: the chunked default re-infers column types per chunk
        df = pd.read_csv(
            fh,
            sep=delim,
            index_col=0,
            header=header,
            dtype=col_dtype,
            low_memory=False,
            skiprows=banner,
        )
    # a delimiter that ends every line parses as one more, empty, column
    if header is None:
        while df.shape[1] > 0 and df.iloc[:, -1].isna().all():
            df = df.iloc[:, :-1]
        df.columns = _headerless_names(path, df.shape[1])
        df.index.name = None
    else:
        trailing = [
            c
            for c in df.columns
            if str(c).startswith("Unnamed: ") and df[c].isna().all()
        ]
        df = df.drop(columns=trailing)

    # NanoString CosMx exprMat: the first (fov, cell_ID) columns identify each cell
    cosmx_obs: pd.DataFrame | None = None
    idx_low = str(df.index.name or "").strip().lower()
    col0_low = str(df.columns[0]).strip().lower() if df.shape[1] >= 1 else ""
    col1_low = (
        str(df.columns[1]).strip().lower() if df.shape[1] >= 2 else ""  # noqa: PLR2004
    )
    if (
        header is not None
        and df.shape[1] >= 2  # noqa: PLR2004
        and idx_low == "fov"
        and col0_low in ("cell_id", "cellid")
    ):
        fov_vals = df.index.astype(str)
        cid_vals = df.iloc[:, 0].astype(str)
        ids = pd.Index(fov_vals + "_" + cid_vals.to_numpy(), name="cell_id")
        fov_num = pd.to_numeric(pd.Series(fov_vals), errors="coerce")
        cosmx_obs = pd.DataFrame(
            {
                "fov": (
                    fov_num.to_numpy() if fov_num.notna().all() else fov_vals.to_numpy()
                ),
                "cell_ID": df.iloc[:, 0].to_numpy(),
            },
            index=ids,
        )
        df = df.iloc[:, 1:].set_axis(ids, axis=0)
    elif (
        header is not None
        and df.shape[1] >= 3  # noqa: PLR2004
        and col0_low == "fov"
        and col1_low in ("cell_id", "cellid")
    ):
        raw_ids = df.index.astype(str)
        fov_vals = df.iloc[:, 0].astype(str)
        cid_vals = df.iloc[:, 1].astype(str)
        use_pair = all(str(v).isdigit() for v in raw_ids[:50])
        ids = (
            pd.Index((fov_vals + "_" + cid_vals).to_numpy(), name="cell_id")
            if use_pair
            else pd.Index(raw_ids, name="cell_id")
        )
        cosmx_obs = pd.DataFrame(
            {"fov": df.iloc[:, 0].to_numpy(), "cell_ID": df.iloc[:, 1].to_numpy()},
            index=ids,
        )
        df = df.iloc[:, 2:].set_axis(ids, axis=0)

    if not df.index.is_unique:
        df.index = pd.Index(_make_unique(df.index.astype(str)), name=df.index.name)
        if cosmx_obs is not None:
            cosmx_obs.index = df.index

    names = df.index.astype(str)
    qc = names.str.startswith("__") | names.str.strip("_").str.lower().isin(_QC_ROWS)
    if qc.any():
        logger.info(
            "%s: dropped %d summary row(s): %s",
            path.name,
            int(qc.sum()),
            list(df.index[qc]),
        )
        df = df[~qc]
        if cosmx_obs is not None:
            cosmx_obs = cosmx_obs.loc[~qc]

    num_cols = pd.Index([c for c, dt in df.dtypes.items() if is_numeric_dtype(dt)])
    cells_in_rows = cosmx_obs is not None or _cells_in_rows(
        df.index, num_cols, path.name
    )
    if cells_in_rows:
        ann = [c for c, dt in df.dtypes.items() if not is_numeric_dtype(dt)]
    else:
        ann = _annotation_columns(df)
        norm = _normalised_cols(df.columns)
        if norm:
            seen = set(ann)
            ann.extend(c for c in norm if c not in seen)
    var = df[ann]
    if ann:
        df = df.drop(columns=ann)
    if df.empty:
        msg = (
            f"{path.name}: read as an empty matrix. Split on {delim!r} into "
            f"0 count columns, {len(ann)} annotation column(s) "
            f"({[str(c) for c in ann]}) and {len(df)} row(s)."
        )
        raise ValueError(msg)
    return _finish_table_read(
        df, var, path.name, cosmx_obs=cosmx_obs, cells_in_rows=cells_in_rows
    )


def _dense_blocks_to_csr(
    block: Callable[[slice, slice], np.ndarray],
    shape: tuple[int, int],
    *,
    transpose: bool,
) -> Any:
    """Stack a dense matrix into CSR (obs x var), one float32 slab at a time."""
    sparse = _require("scipy.sparse")
    nr, nc = shape
    if transpose:
        # Each (genes x chunk_cells) CSC block .T is a zero-copy CSR block
        chunks = [
            sparse.csc_matrix(block(slice(None), slice(j, j + 1024))).T
            for j in range(0, nc, 1024)
        ]
    else:
        chunks = [
            sparse.csr_matrix(block(slice(i, i + 2048), slice(None)))
            for i in range(0, nr, 2048)
        ]
    return (
        chunks[0].tocsr() if len(chunks) == 1 else sparse.vstack(chunks, format="csr")
    )


def _frame_to_matrix(df: pd.DataFrame, *, transpose: bool) -> Any:
    """Convert a numeric counts DataFrame to (obs x var), made sparse in slabs."""
    nr, nc = df.shape
    n_elem = nr * nc
    sc_shaped = (
        nr >= 64  # noqa: PLR2004
        if not transpose
        else (mostly_barcodes(df.columns) and nc >= 64)  # noqa: PLR2004
    )
    if n_elem >= _SPARSE_AUTO_ELEMENTS or sc_shaped:
        try:
            sparse = _require("scipy.sparse")
        except ImportError:
            sparse = None
        if sparse is not None:
            probe = df.iloc[: min(nr, 256), : min(nc, 32)].to_numpy()
            if int(np.count_nonzero(probe)) <= int(probe.size) // 2:
                return _dense_blocks_to_csr(
                    lambda rows, cols: df.iloc[rows, cols].to_numpy(
                        dtype=np.float32, copy=False
                    ),
                    (nr, nc),
                    transpose=transpose,
                )

    arr = df.to_numpy(dtype=np.float32)
    return arr.T if transpose else arr


def _finish_table_read(
    df: pd.DataFrame,
    var: pd.DataFrame,
    name: str,
    *,
    cosmx_obs: pd.DataFrame | None = None,
    cells_in_rows: bool,
) -> tuple[Any, pd.DataFrame, pd.DataFrame]:
    if cells_in_rows:
        logger.info("%s: cells are in rows; read without transposing", name)
        cells = var.set_axis(df.index.astype(str))
        if cosmx_obs is not None:
            for cn in cosmx_obs.columns:
                if cn not in cells.columns:
                    cells[cn] = cosmx_obs[cn].to_numpy()
        cells = _attach_grid_coords(cells, cells.index)
        cols = pd.DataFrame(index=df.columns)
        x = _frame_to_matrix(df, transpose=False)
        return x, cells, cols
    cols = pd.DataFrame(index=df.columns)
    x = _frame_to_matrix(df, transpose=True)
    return x, cols, var
