"""
Label clusters by marker scores.

Inputs use cells by genes.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# sampled values catch normalised matrices without a scan of all entries
_SAMPLED_VALUES = 10_000


def _cells_by_genes(x: Any) -> tuple[Any, pd.Index]:
    """Take (matrix, gene names) out of an AnnData, a CountMatrix or a frame."""
    if isinstance(x, pd.DataFrame):
        return x.to_numpy(), x.columns
    var = getattr(x, "var", None)
    if var is not None and getattr(x, "X", None) is not None:
        return x.X, pd.Index(var.index)
    msg = (
        "x must be cells by genes: an AnnData, a CountMatrix, or a DataFrame "
        "whose columns are gene names."
    )
    raise TypeError(msg)


def _looks_like_counts(x: Any) -> bool:
    """Infer raw counts from whole non-negative values."""
    values = x.data if hasattr(x, "nnz") else np.asarray(x).ravel()
    if values.size > _SAMPLED_VALUES:
        values = values[:: max(1, values.size // _SAMPLED_VALUES)]
    return bool(np.all(values >= 0) and np.all(values == np.trunc(values)))


def quick_annotation(
    x: Any,
    clusters: Any,
    markers: dict[str, list[str]],
    normalize: bool | Literal["auto"] = "auto",
) -> pd.Series:
    """
    Label each cluster with its highest-scoring marker set.

    Scores each marker set per cell, averages by cluster, then labels by the
    best set. Marker sets absent from `x` are dropped.

    Scores are unscaled across sets, so broad housekeeping sets can win.

    Args:
        x: A cells by genes matrix: an AnnData, a CountMatrix, or a DataFrame.
        clusters: Cluster assignment per cell, one entry per row of `x`.
        markers: Marker gene lists, keyed by cell type.
        normalize: Scale each cell to 10,000 counts and log1p. "auto" does it
            when `x` holds whole numbers.

    Returns:
        Labels indexed by cluster, with the cluster by marker-set score frame
        in `.attrs["scores"]`.

    """
    matrix, genes = _cells_by_genes(x)
    clusters = np.asarray(clusters)
    if len(clusters) != matrix.shape[0]:
        msg = f"clusters has {len(clusters)} entries, x has {matrix.shape[0]} cells"
        raise ValueError(msg)
    if not isinstance(markers, dict) or not markers:
        msg = "markers must be a non-empty dict of gene lists, keyed by cell type"
        raise TypeError(msg)

    position = pd.Series(np.arange(len(genes)), index=genes)
    position = position[~position.index.duplicated()]
    found = {k: [g for g in v if g in position.index] for k, v in markers.items()}
    empty = [k for k, v in found.items() if not v]
    if empty:
        logger.warning("no genes found for %s; dropping", ", ".join(empty))
        found = {k: v for k, v in found.items() if v}
    if not found:
        msg = "none of the marker genes are in x"
        raise ValueError(msg)

    if normalize == "auto":
        normalize = _looks_like_counts(matrix)

    # library size needs every gene. Only marker columns are sliced
    total = np.asarray(matrix.sum(axis=1)).ravel().astype(float)
    keep = position[sorted({g for v in found.values() for g in v})]
    sub = matrix[:, keep.to_numpy()]
    at = pd.Series(np.arange(len(keep)), index=keep.index)
    if hasattr(sub, "nnz"):
        sub = sub.tocsr().astype(np.float32, copy=True)
        if normalize:
            total[total == 0] = 1.0
            scale = np.repeat((1e4 / total).astype(np.float32), np.diff(sub.indptr))
            sub.data *= scale
            np.log1p(sub.data, out=sub.data)
        scores = pd.DataFrame(
            {
                k: np.asarray(sub[:, at[v].to_numpy()].mean(axis=1)).ravel()
                for k, v in found.items()
            }
        )
    else:
        sub = np.asarray(sub, dtype=float)
        if normalize:
            total[total == 0] = 1.0
            sub = np.log1p(sub * (1e4 / total)[:, None])
        scores = pd.DataFrame(
            {k: sub[:, at[v].to_numpy()].mean(axis=1) for k, v in found.items()}
        )
    by_cluster = scores.groupby(clusters, observed=True).mean()

    labels = pd.Series(
        by_cluster.columns.to_numpy()[by_cluster.to_numpy().argmax(axis=1)],
        index=by_cluster.index,
        name="celltype",
    )
    labels.attrs["scores"] = by_cluster
    return labels


def neighbor_agreement(neighbors: Any, labels: Any, batch: Any = None) -> pd.Series:
    """
    Give the share of neighbours that have the same label as their cell.

    With `batch`, only the neighbours from a different batch count. This shows
    whether labels agree across studies after an integration. A pair with a
    missing label is not counted.

    Args:
        neighbors: Integer array with one row for each cell. A row holds the
            positions of the nearest neighbours of the cell, without the cell
            itself.
        labels: One label for each cell, or a data frame with one column for
            each set of labels.
        batch: The batch of each cell, for example the study.

    Returns:
        One share for each set of labels. With `batch`, the first entry
        `other_batch` is the share of neighbours from a different batch.

    """
    neighbors = np.asarray(neighbors)
    sets = (
        labels if isinstance(labels, pd.DataFrame) else pd.DataFrame({"labels": labels})
    )
    other, shares = np.True_, {}
    if batch is not None:
        code = pd.factorize(np.asarray(batch, dtype=object))[0]
        other = code[neighbors] != code[:, None]
        shares["other_batch"] = other.mean()
    for name in sets.columns:
        # integer codes compare faster than labels; -1 marks a missing label
        code = pd.factorize(sets[name])[0]
        near = code[neighbors]
        counted = other & (near >= 0) & (code >= 0)[:, None]
        same = ((near == code[:, None]) & counted).sum()
        # zero pairs would divide by zero
        pairs = counted.sum()
        shares[name] = same / pairs if pairs else np.nan
    return pd.Series(shares)
