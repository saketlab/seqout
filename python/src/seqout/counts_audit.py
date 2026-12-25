"""
Audit of units before they are combined.

Mirrors `R/R/counts_audit.R`. Imports without the `counts` extra.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from collections.abc import Sequence

logger = logging.getLogger(__name__)

_AUDIT_METADATA_AXES: dict[str, dict[str, Any]] = {
    "donor": {
        "exact": frozenset(
            {
                "donor",
                "donor_id",
                "donorid",
                "patient",
                "patient_id",
                "patientid",
                "subject",
                "subject_id",
                "subjectid",
                "individual",
                "individual_id",
                "participant",
                "participant_id",
                "case",
                "case_id",
                "orig_ident",
                "mouse",
                "mouse_id",
                "animal",
                "animal_id",
            }
        ),
        "tokens": frozenset(
            {"donor", "patient", "subject", "individual", "participant"}
        ),
    },
    "batch": {
        "exact": frozenset(
            {
                "batch",
                "batch_id",
                "batchid",
                "library",
                "library_id",
                "libraryid",
                "run",
                "run_id",
                "run_accession",
                "lane",
                "pool",
                "gem_group",
                "seq_batch",
                "sequencing_batch",
                "sequencing_run",
                "chemistry_batch",
                "chip",
                "flowcell",
                "batch_effect",
            }
        ),
        "tokens": frozenset({"batch", "library", "lane", "flowcell", "run"}),
    },
    "tissue": {
        "exact": frozenset(
            {
                "tissue",
                "tissue_type",
                "tissue_site",
                "tissue_primary_site",
                "tissue_site_type",
                "organ",
                "anatomic_site",
                "original_anatomic_site",
                "anatomic_location",
                "anatomic_location_of_scrna_seq_specimen",
                "site",
                "region",
                "compartment",
                "source_name",
                "body_site",
                "biopsy_site",
            }
        ),
        "tokens": frozenset({"tissue", "organ", "anatomic", "site", "compartment"}),
    },
    "disease": {
        "exact": frozenset(
            {
                "disease",
                "disease_status",
                "disease_state",
                "condition",
                "diagnosis",
                "phenotype",
                "status",
                "group",
                "treatment",
                "clinical_status",
                "hpv_status",
                "tumor_status",
                "pathology",
                "cancer_type",
                "genotype",
            }
        ),
        "tokens": frozenset(
            {"disease", "condition", "diagnosis", "phenotype", "treatment", "pathology"}
        ),
    },
    "sex": {
        "exact": frozenset(
            {
                "sex",
                "gender",
                "biological_sex",
                "inferred_sex",
                "donor_sex",
                "patient_sex",
            }
        ),
        "tokens": frozenset({"sex", "gender"}),
    },
    "age": {
        "exact": frozenset(
            {
                "age",
                "age_years",
                "age_days",
                "patient_age",
                "donor_age",
                "development_stage",
                "developmental_stage",
                "timepoint",
                "time_point",
            }
        ),
        "tokens": frozenset({"age"}),
    },
    "platform": {
        "exact": frozenset(
            {
                "platform",
                "platform_ref",
                "platform_id",
                "assay",
                "assay_type",
                "assay_category",
                "technology",
                "chemistry",
                "library_strategy",
                "instrument",
                "instrument_model",
                "seq_platform",
                "sequencing_platform",
            }
        ),
        "tokens": frozenset(
            {"platform", "assay", "chemistry", "technology", "instrument"}
        ),
    },
}

_TOKEN_AXIS_ORDER = ("platform", "donor", "batch", "tissue", "disease", "sex", "age")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_SKEL_RE = re.compile(r"[^a-z0-9]")

_ENSG_VER_RE = re.compile(r"^ENSG\d{6,}\.\d+$")
_ENSG_PLAIN_RE = re.compile(r"^ENSG\d{6,}$")
_ENSMUSG_VER_RE = re.compile(r"^ENSMUSG\d{6,}\.\d+$")
_ENSMUSG_PLAIN_RE = re.compile(r"^ENSMUSG\d{6,}$")
_ENS_OTHER_VER_RE = re.compile(r"^ENS[A-Z]+G\d{6,}\.\d+$")
_ENS_OTHER_PLAIN_RE = re.compile(r"^ENS[A-Z]+G\d{6,}$")
_PEAK_RE = re.compile(r"^(?:chr)?[0-9A-Za-z_]+[:-]\d+-\d+$")
_HGNC_RE = re.compile(
    r"^(?:[A-Z][A-Z0-9.-]*|C[0-9XY]+orf\d+[A-Z0-9.-]*|"
    r"MT-[A-Z0-9.-]+|[A-Z0-9-]+-C[0-9XY]+orf\d+)$"
)
_MGI_RE = re.compile(
    r"^(?:[A-Z][0-9-]*[a-z][A-Za-z0-9.-]*|mt-[A-Za-z0-9.-]+|"
    r"\d{4,}[A-Za-z0-9]+Rik\d*|Gm\d+)$"
)
_ENS_VERSIONED_ANY_RE = re.compile(r"^ENS[A-Z]*G\d{6,}\.\d+$")
_UNIQUE_SUFFIX_RE = re.compile(r"[.-]\d+$")

_UNFILTERED_UMI_CUTOFF = 50.0
_FILTERED_UMI_CUTOFF = 1000.0
_HEAVY_DROP_PCT = 10.0
_MAJOR_NS_FRAC = 0.5
# CellRanger GRCh38 references name lncRNAs by ENSG id
_MIXED_ENS_FRAC = 0.35
_MIXED_SYM_FRAC = 0.25
_PROBE_SLICE = 64
_PROBE_NNZ = 4096


def _norm_col_name(col: str) -> str:
    return _NON_ALNUM_RE.sub("_", str(col).strip().lower()).strip("_")


def classify_meta_axis(col_name: str) -> str | None:
    """Map a metadata column name to one of the axes, or None."""
    norm = _norm_col_name(col_name)
    if not norm:
        return None
    for axis, spec in _AUDIT_METADATA_AXES.items():
        if norm in spec["exact"]:
            return axis
    tokens = set(norm.split("_"))
    for axis in _TOKEN_AXIS_ORDER:
        if tokens & _AUDIT_METADATA_AXES[axis]["tokens"]:
            return axis
    return None


def classify_feature_namespace(ids: Sequence[str]) -> str:  # noqa: PLR0911
    """Name the namespace of a unit's feature IDs."""
    clean = [s for x in ids if (s := str(x).strip())]
    n = len(clean)
    if n == 0:
        return "empty"

    n_ensg_ver = n_ensg_plain = 0
    n_ensmusg_ver = n_ensmusg_plain = 0
    n_ens_other_ver = n_ens_other_plain = 0
    n_peaks = n_hgnc = n_mgi = 0

    for tok in clean:
        if _ENSG_VER_RE.match(tok):
            n_ensg_ver += 1
        elif _ENSG_PLAIN_RE.match(tok):
            n_ensg_plain += 1
        elif _ENSMUSG_VER_RE.match(tok):
            n_ensmusg_ver += 1
        elif _ENSMUSG_PLAIN_RE.match(tok):
            n_ensmusg_plain += 1
        elif _ENS_OTHER_VER_RE.match(tok):
            n_ens_other_ver += 1
        elif _ENS_OTHER_PLAIN_RE.match(tok):
            n_ens_other_plain += 1
        elif _PEAK_RE.match(tok):
            n_peaks += 1
        elif _HGNC_RE.match(tok):
            n_hgnc += 1
        elif _MGI_RE.match(tok):
            n_mgi += 1

    n_ens = (
        n_ensg_ver
        + n_ensg_plain
        + n_ensmusg_ver
        + n_ensmusg_plain
        + n_ens_other_ver
        + n_ens_other_plain
    )
    f_ens = n_ens / n
    f_peak = n_peaks / n
    f_hgnc = n_hgnc / n
    f_mgi = n_mgi / n

    if f_peak >= _MAJOR_NS_FRAC:
        return "genomic_peaks"
    if (f_ens >= _MIXED_ENS_FRAC and (f_hgnc + f_mgi) >= _MIXED_ENS_FRAC) or (
        f_hgnc >= _MIXED_SYM_FRAC and f_mgi >= _MIXED_SYM_FRAC
    ):
        return "mixed"
    if f_ens >= _MAJOR_NS_FRAC:
        n_ensg = n_ensg_ver + n_ensg_plain
        n_ensmusg = n_ensmusg_ver + n_ensmusg_plain
        if n_ensg >= n_ensmusg and n_ensg > 0:
            if n_ensg_ver == 0:
                return "Ensembl ENSG"
            if n_ensg_ver == n_ensg:
                return "Ensembl ENSG (versioned)"
            return "Ensembl ENSG (mixed versioned)"
        if n_ensmusg > 0:
            if n_ensmusg_ver == 0:
                return "Ensembl ENSMUSG"
            if n_ensmusg_ver == n_ensmusg:
                return "Ensembl ENSMUSG (versioned)"
            return "Ensembl ENSMUSG (mixed versioned)"
        return "Ensembl (versioned)" if n_ens_other_ver > 0 else "Ensembl"
    if f_hgnc >= _MAJOR_NS_FRAC:
        return "HGNC symbol"
    if f_mgi >= _MAJOR_NS_FRAC:
        return "MGI symbol"
    return "mixed" if (f_ens + f_hgnc + f_mgi) >= _MIXED_ENS_FRAC else "other"


def _count_duplicate_symbols(ids: Sequence[str], var: pd.DataFrame | None) -> int:
    as_str = [str(x) for x in ids]
    raw_dup = len(as_str) - len(set(as_str))

    # GENCODE clones (AC004556.1) are not make.unique copies
    non_ens = [x for x in as_str if not _ENS_VERSIONED_ANY_RE.match(x)]
    suff_dup = 0
    if non_ens:
        bases = [_UNIQUE_SUFFIX_RE.sub("", x) for x in non_ens]
        bare_set = {x for b, x in zip(bases, non_ens, strict=True) if b == x}
        if bare_set:
            suff_dup = sum(
                b != x and b in bare_set for b, x in zip(bases, non_ens, strict=True)
            )

    var_dup = 0
    if isinstance(var, pd.DataFrame) and len(var) == len(as_str):
        by_low = {str(c).lower(): c for c in var.columns}
        for want in ("symbol", "gene_name", "gene_names"):
            if want in by_low:
                vals = [
                    s
                    for v in var[by_low[want]].dropna().astype(str)
                    if (s := v.strip())
                ]
                var_dup = len(vals) - len(set(vals))
                break

    return max(raw_dup, suff_dup, var_dup)


def _matrix_scale_stats(x: Any) -> dict[str, Any]:
    shape = getattr(x, "shape", (0, 0))
    n_obs = int(shape[0]) if len(shape) >= 1 else 0
    n_var = int(shape[1]) if len(shape) >= 2 else 0  # noqa: PLR2004
    if n_obs == 0 or n_var == 0:
        return {
            "n_cells": 0,
            "median_umi": float("nan"),
            "is_integer_counts": True,
            "scale_class": "empty",
        }
    if hasattr(x, "nnz"):
        totals = np.asarray(x.sum(axis=1)).ravel().astype(float)
        probe = np.asarray(x.data[:_PROBE_NNZ], dtype=float)
    else:
        arr = np.asarray(x)
        totals = np.nansum(arr, axis=1).astype(float)
        probe = np.asarray(
            arr[: min(n_obs, _PROBE_SLICE), : min(n_var, _PROBE_SLICE)], dtype=float
        ).ravel()

    med_umi = float(np.nanmedian(totals)) if totals.size else float("nan")
    finite = probe[np.isfinite(probe)]
    has_neg = bool(finite.size and np.any(finite < 0))
    is_int = not finite.size or (
        not has_neg and bool(np.all(np.abs(finite - np.round(finite)) < 1e-6))  # noqa: PLR2004
    )
    if has_neg:
        scale_class = "scaled_or_negative"
    elif not is_int:
        scale_class = "non_integer_normalized"
    elif np.isfinite(med_umi) and med_umi < _UNFILTERED_UMI_CUTOFF:
        scale_class = "unfiltered_droplets"
    else:
        scale_class = "filtered_counts"
    return {
        "n_cells": n_obs,
        "median_umi": round(med_umi, 2) if np.isfinite(med_umi) else float("nan"),
        "is_integer_counts": is_int,
        "scale_class": scale_class,
    }


def _non_missing_columns(obs: pd.DataFrame) -> list[str]:
    if not isinstance(obs, pd.DataFrame) or obs.empty or obs.shape[1] == 0:
        return []
    keep: list[str] = []
    for col in obs.columns:
        s = obs[col]
        if s.dtype.kind in ("O", "U", "S") or isinstance(
            s.dtype, (pd.StringDtype, pd.CategoricalDtype)
        ):
            non_na = s.dropna()
            if not non_na.empty and non_na.astype(str).str.strip().ne("").any():
                keep.append(str(col))
        elif s.notna().any():
            keep.append(str(col))
    return keep


def _reconcile_metadata(
    obs_list: list[pd.DataFrame], labels: list[str]
) -> dict[str, Any]:
    n_units = len(obs_list)
    present_cols = [set(_non_missing_columns(obs)) for obs in obs_list]
    all_cols = list(dict.fromkeys(c for cols in present_cols for c in cols))
    col_axes = {c: classify_meta_axis(c) for c in all_cols}

    matched_rows: list[dict[str, Any]] = []
    partial_rows: list[dict[str, Any]] = []
    for col in all_cols:
        in_unit = [col in cols for cols in present_cols]
        n_p = sum(in_unit)
        ax = col_axes[col] or ""
        if n_p == n_units:
            matched_rows.append(
                {"column": col, "axis": ax, "n_present": n_p, "n_total": n_units}
            )
        elif n_p > 0:
            missing = [lbl for lbl, ok in zip(labels, in_unit, strict=True) if not ok]
            partial_rows.append(
                {
                    "column": col,
                    "axis": ax,
                    "n_present": n_p,
                    "n_total": n_units,
                    "missing_units": ", ".join(missing),
                }
            )

    drift_rows: list[dict[str, str]] = []
    seen_drift_axes: set[str] = set()

    def drift_detail(cols: list[str]) -> str | None:
        """None when the same units carry every column."""
        units = {
            c: tuple(
                lbl for lbl, own in zip(labels, present_cols, strict=True) if c in own
            )
            for c in cols
        }
        if len(set(units.values())) < 2:  # noqa: PLR2004
            return None
        return " vs ".join(
            f"'{c}' ({len(u)}/{n_units}: {', '.join(u[:3])})" for c, u in units.items()
        )

    # axis synonyms: Sex vs gender
    for axis in _AUDIT_METADATA_AXES:
        axis_cols = [c for c in all_cols if col_axes[c] == axis]
        if len(axis_cols) < 2:  # noqa: PLR2004
            continue
        detail = drift_detail(axis_cols)
        if detail is None:
            continue
        seen_drift_axes.add(axis)
        drift_rows.append(
            {"axis": axis, "variants": ", ".join(axis_cols), "detail": detail}
        )

    # spelling variants: CellType vs cell_type
    by_skel: dict[str, list[str]] = {}
    for col in all_cols:
        sk = _SKEL_RE.sub("", col.lower())
        if sk:
            by_skel.setdefault(sk, []).append(col)
    for sk, variants in by_skel.items():
        if len(variants) < 2:  # noqa: PLR2004
            continue
        var_axes = {col_axes[c] for c in variants if col_axes[c] is not None}
        if len(var_axes) == 1 and next(iter(var_axes)) in seen_drift_axes:
            continue
        detail = drift_detail(variants)
        if detail is None:
            continue
        drift_rows.append(
            {
                "axis": next(iter(var_axes)) if len(var_axes) == 1 else sk,
                "variants": ", ".join(variants),
                "detail": detail,
            }
        )

    present_axes = {ax for ax in col_axes.values() if ax is not None}
    unavailable = [ax for ax in _AUDIT_METADATA_AXES if ax not in present_axes]

    return {
        "matched": pd.DataFrame(
            matched_rows, columns=["column", "axis", "n_present", "n_total"]
        ),
        "partially_present": pd.DataFrame(
            partial_rows,
            columns=["column", "axis", "n_present", "n_total", "missing_units"],
        ),
        "naming_drift": pd.DataFrame(
            drift_rows, columns=["axis", "variants", "detail"]
        ),
        "unavailable": unavailable,
    }


def _extract_parts(
    item: Any,
) -> tuple[Any, pd.DataFrame, pd.DataFrame, list[dict[str, Any]], bool]:
    """Read (X, obs, var, sidecar_joins, gene_name_failed) from matrix or AnnData."""
    x = item.X
    obs = item.obs
    var = item.var
    joins = getattr(item, "sidecar_joins", None)
    if joins is None and hasattr(item, "uns") and isinstance(item.uns, dict):
        joins = item.uns.get("seqout", {}).get("sidecar_joins", [])
    gene_failed = bool(getattr(item, "gene_name_failed", False))
    return x, obs, var, list(joins or []), gene_failed


def own_combine_report(item: Any) -> dict[str, Any] | None:
    """Combine report that a CountMatrix or AnnData already carries."""
    rep = getattr(item, "combine_report", None)
    if rep is None:
        rep = (getattr(item, "uns", None) or {}).get("seqout_combine_report")
    return rep


def _gene_name_warning(units: Sequence[str]) -> str:
    return (
        f"Gene-name resolution incomplete or failed for {len(units)} "
        f"unit(s): {', '.join(units[:5])}."
    )


def flag_gene_name_failure(report: dict[str, Any]) -> None:
    """Record that naming the genes failed after the units were combined."""
    features = report["features"]
    ensembl = [
        u for u, ns in features["namespaces"].items() if ns.startswith("Ensembl")
    ]
    units = list(dict.fromkeys([*features["gene_name_resolution_failed"], *ensembl]))
    features["gene_name_resolution_failed"] = units
    report["warnings"] = [
        w for w in report["warnings"] if not w.startswith("Gene-name resolution")
    ] + [_gene_name_warning(units)]


def build_combine_report(
    items: Sequence[Any],
    labels: Sequence[str],
    *,
    join: str = "inner",
    failed_units: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the pre-combine report. Every value serialises to HDF5."""
    labels_list = [str(lbl) for lbl in labels]
    failed_rows = [
        {
            "unit": str(f.get("unit", "")),
            "sample": str(f.get("sample") or ""),
            "reason": str(f.get("reason", "")),
            "cache_paths": ", ".join(str(p) for p in (f.get("paths") or ())),
        }
        for f in (failed_units or ())
    ]
    # a matrix that was itself combined counts as its units
    n_units = 0
    nested: list[dict[str, Any]] = []
    for item, lbl in zip(items, labels_list, strict=True):
        rep = own_combine_report(item)
        n_units += int(rep["n_units_combined"]) if rep else 1
        if rep:
            nested.extend(
                {**row, "unit": f"{lbl}/{row['unit']}"}
                for row in rep["units"]["failed"].to_dict("records")
            )
    failed_rows = nested + failed_rows
    failed_df = pd.DataFrame(
        failed_rows, columns=["unit", "sample", "reason", "cache_paths"]
    )
    n_failed = len(failed_df)
    n_requested = n_units + n_failed

    extracted = [_extract_parts(item) for item in items]
    feature_lists = [list(var.index.astype(str)) for _, _, var, _, _ in extracted]
    feature_sets = [set(fl) for fl in feature_lists]
    namespaces = {
        lbl: classify_feature_namespace(fl)
        for lbl, fl in zip(labels_list, feature_lists, strict=True)
    }
    non_empty_ns = {ns for ns in namespaces.values() if ns != "empty"}
    namespace_mismatch = len(non_empty_ns) > 1

    shared = set.intersection(*feature_sets) if feature_sets else set()
    union = set.union(*feature_sets) if feature_sets else set()
    n_intersection = len(shared)
    n_union = len(union)

    per_unit_rows: list[dict[str, Any]] = []
    gene_failed: list[str] = []
    resolved_flags: list[bool] = []
    for lbl, fl, fs, (_, _, var, _, g_fail) in zip(
        labels_list, feature_lists, feature_sets, extracted, strict=True
    ):
        n_f = len(fs)
        n_drop = n_f - n_intersection if join == "inner" else 0
        pct_drop = round(100.0 * n_drop / n_f, 2) if n_f > 0 else 0.0
        n_dup = _count_duplicate_symbols(fl, var)
        per_unit_rows.append(
            {
                "unit": lbl,
                "namespace": namespaces[lbl],
                "n_features": n_f,
                "n_dropped": n_drop,
                "pct_dropped": pct_drop,
                "n_duplicate_symbols": n_dup,
            }
        )
        if g_fail:
            gene_failed.append(lbl)
        resolved_flags.append(
            isinstance(var, pd.DataFrame) and "gene_id" in var.columns
        )

    if any(resolved_flags):
        for lbl, rflag in zip(labels_list, resolved_flags, strict=True):
            if (
                not rflag
                and namespaces[lbl].startswith("Ensembl")
                and lbl not in gene_failed
            ):
                gene_failed.append(lbl)

    symbol_conflicts = detect_symbol_conflicts(items, labels_list, shared_ids=shared)

    features_per_unit = pd.DataFrame(
        per_unit_rows,
        columns=[
            "unit",
            "namespace",
            "n_features",
            "n_dropped",
            "pct_dropped",
            "n_duplicate_symbols",
        ],
    )

    metadata = _reconcile_metadata([obs for _, obs, _, _, _ in extracted], labels_list)

    scale_stats = [_matrix_scale_stats(x) for x, _, _, _, _ in extracted]
    comp_rows = [
        {
            "unit": lbl,
            "status": "combined",
            "n_cells": st["n_cells"],
            "median_umi": st["median_umi"],
            "is_integer_counts": st["is_integer_counts"],
            "scale_class": st["scale_class"],
        }
        for lbl, st in zip(labels_list, scale_stats, strict=True)
    ]
    comp_rows.extend(
        {
            "unit": frow["unit"],
            "status": "failed",
            "n_cells": 0,
            "median_umi": float("nan"),
            "is_integer_counts": False,
            "scale_class": "failed",
        }
        for frow in failed_rows
    )
    completeness = pd.DataFrame(
        comp_rows,
        columns=[
            "unit",
            "status",
            "n_cells",
            "median_umi",
            "is_integer_counts",
            "scale_class",
        ],
    )

    scale_anomalies: list[str] = []
    non_empty = [
        (lbl, st)
        for lbl, st in zip(labels_list, scale_stats, strict=True)
        if st["n_cells"] > 0
    ]
    if len(non_empty) >= 2:  # noqa: PLR2004
        raw_units = [lbl for lbl, st in non_empty if st["is_integer_counts"]]
        norm_units = [lbl for lbl, st in non_empty if not st["is_integer_counts"]]
        if raw_units and norm_units:
            scale_anomalies.append(
                f"Mixed raw integer counts ({', '.join(raw_units[:3])}) and "
                f"non-integer/normalized matrices ({', '.join(norm_units[:3])})."
            )
        int_units = [
            (lbl, st["median_umi"])
            for lbl, st in non_empty
            if st["is_integer_counts"] and np.isfinite(st["median_umi"])
        ]
        low = [(lbl, m) for lbl, m in int_units if m < _UNFILTERED_UMI_CUTOFF]
        high = [(lbl, m) for lbl, m in int_units if m > _FILTERED_UMI_CUTOFF]
        if low and high:
            low_str = ", ".join(f"{lbl} ({m:.0f})" for lbl, m in low[:3])
            high_str = ", ".join(f"{lbl} ({m:.0f})" for lbl, m in high[:3])
            scale_anomalies.append(
                f"Mixed unfiltered droplets (median UMI < 50: {low_str}) and "
                f"filtered count matrices (median UMI > 1,000: {high_str})."
            )

    sidecar_rows = [
        {
            "unit": lbl,
            "file": str(j.get("file", "")),
            "level": str(j.get("level", "cell")),
            "matched": int(j.get("matched", 0)),
            "total": int(j.get("total", 0)),
            "coverage_pct": round(float(j.get("coverage_pct", 0.0)), 2),
        }
        for lbl, (_, _, _, joins, _) in zip(labels_list, extracted, strict=True)
        for j in joins
    ]
    sidecar_joins = pd.DataFrame(
        sidecar_rows,
        columns=["unit", "file", "level", "matched", "total", "coverage_pct"],
    )

    warnings_list: list[str] = []
    if n_failed > 0:
        f_names = ", ".join(failed_df["unit"].tolist()[:5])
        warnings_list.append(
            f"Partial cohort: combined {n_units}/{n_requested} units "
            f"({n_failed} failed/skipped: {f_names})."
        )
    if namespace_mismatch:
        by_ns: dict[str, list[str]] = {}
        for lbl, ns in namespaces.items():
            by_ns.setdefault(ns, []).append(lbl)
        ns_desc = "; ".join(f"{ns} ({', '.join(us[:3])})" for ns, us in by_ns.items())
        warnings_list.append(f"Feature namespace mismatch across units: {ns_desc}.")
    if gene_failed:
        warnings_list.append(_gene_name_warning(gene_failed))
    if not symbol_conflicts.empty:
        ex = "; ".join(
            f"{r['gene_id']} ({r['symbols']})"
            for _, r in symbol_conflicts.head(3).iterrows()
        )
        warnings_list.append(
            f"Cross-sample gene-symbol disagreement for {len(symbol_conflicts)} "
            f"feature(s): {ex}."
        )
    if join == "inner":
        heavy = features_per_unit[features_per_unit["pct_dropped"] > _HEAVY_DROP_PCT]
        if not heavy.empty:
            top = heavy.sort_values("pct_dropped", ascending=False).head(3)
            detail = ", ".join(
                f"{r['unit']} loses {int(r['n_dropped'])} ({r['pct_dropped']:.1f}%)"
                for _, r in top.iterrows()
            )
            warnings_list.append(
                f"Feature intersection drops >10% of features "
                f"({n_intersection} shared of {n_union} union): {detail}."
            )
    for _, row in metadata["naming_drift"].iterrows():
        warnings_list.append(
            f"Metadata naming drift for {row['axis']}: {row['detail']}."
        )
    warnings_list.extend(scale_anomalies)

    return {
        "n_units_requested": n_requested,
        "n_units_combined": n_units,
        "n_units_failed": n_failed,
        "join": join,
        "warnings": warnings_list,
        "features": {
            "namespaces": namespaces,
            "namespace_mismatch": namespace_mismatch,
            "n_intersection": n_intersection,
            "n_union": n_union,
            "per_unit": features_per_unit,
            "gene_name_resolution_failed": gene_failed,
            "symbol_conflicts": symbol_conflicts,
        },
        "metadata": metadata,
        "units": {
            "completeness": completeness,
            "failed": failed_df,
            "scale_anomalies": scale_anomalies,
            "sidecar_joins": sidecar_joins,
        },
    }


def emit_combine_report(report: dict[str, Any]) -> None:
    """Log the pre-combine summary and a warning per hazard."""
    f = report["features"]
    m = report["metadata"]
    u = report["units"]

    ns_uniq = list(
        dict.fromkeys(ns for ns in f["namespaces"].values() if ns != "empty")
    )
    ns_str = " / ".join(ns_uniq) if ns_uniq else "unknown"
    matched_str = (
        ", ".join(m["matched"]["column"].tolist()[:8])
        if not m["matched"].empty
        else "none"
    )
    partial_str = (
        "; ".join(
            f"{r['column']} ({int(r['n_present'])}/{int(r['n_total'])}; "
            f"missing: {r['missing_units']})"
            for _, r in m["partially_present"].head(5).iterrows()
        )
        if not m["partially_present"].empty
        else "none"
    )
    drift_str = (
        "; ".join(
            f"{r['axis']} [{r['variants']}]" for _, r in m["naming_drift"].iterrows()
        )
        if not m["naming_drift"].empty
        else "none"
    )
    unavail_str = ", ".join(m["unavailable"]) if m["unavailable"] else "none"
    logger.info(
        "Pre-combine cohort audit (%d/%d units combined, join=%r) | "
        "Features (%s): %d shared / %d union | "
        "Metadata matched: %s | partially present: %s | "
        "naming drift: %s | not checked/unavailable: %s",
        report["n_units_combined"],
        report["n_units_requested"],
        report["join"],
        ns_str,
        f["n_intersection"],
        f["n_union"],
        matched_str,
        partial_str,
        drift_str,
        unavail_str,
    )
    if not u["sidecar_joins"].empty:
        sc_str = "; ".join(
            f"{r['unit']} [{r['file']}/{r['level']}: "
            f"{int(r['matched'])}/{int(r['total'])} ({r['coverage_pct']:.1f}%)]"
            for _, r in u["sidecar_joins"].head(5).iterrows()
        )
        logger.info("Sidecar joins: %s", sc_str)

    if report["warnings"]:
        logger.warning(
            "Pre-combine cohort compatibility warning(s):\n  - %s",
            "\n  - ".join(report["warnings"]),
        )


def combine_audit(
    matrices: dict[str, Any] | Sequence[Any],
    labels: list[str] | None = None,
    *,
    join: str = "inner",
    failed_units: Sequence[dict[str, Any]] | None = None,
    quiet: bool = False,
) -> dict[str, Any]:
    """
    Check whether matrices can be combined.

    Compares their feature namespaces and overlap, donor, batch and clinical
    columns, matrix scales, and the share of cells that deposited tables annotate.

    Args:
        matrices: Mapping of `{label: CountMatrix | AnnData}` or sequence of
            `CountMatrix` / `AnnData` objects.
        labels: One name per matrix. Defaults to the dict keys, then indices.
        join: "inner" or "outer".
        failed_units: Records of the units that `skip_failed=True` skipped.
        quiet: Log the warnings without the summary.

    Returns:
        The report, as stored in `adata.uns["seqout_combine_report"]`.

    """
    if isinstance(matrices, dict):
        items = list(matrices.values())
        keys = (
            [str(k) for k in matrices] if labels is None else [str(x) for x in labels]
        )
    else:
        items = list(matrices)
        keys = (
            [str(i) for i in range(len(items))]
            if labels is None
            else [str(x) for x in labels]
        )
    if not items:
        msg = "matrices is empty"
        raise ValueError(msg)
    if len(keys) != len(items):
        msg = f"labels has {len(keys)} entries, matrices has {len(items)}"
        raise ValueError(msg)
    report = build_combine_report(items, keys, join=join, failed_units=failed_units)
    if not quiet:
        emit_combine_report(report)
    return report


_SYMBOL_COL_PRIORITY = ("gene_name", "symbol", "gene_names")
_PER_SAMPLE_COLS = [
    "unit",
    "sample",
    "original_namespace",
    "final_namespace",
    "source",
    "symbol_column",
    "species",
    "release",
    "assembly",
    "annotation_source",
    "n_features",
    "n_mapped",
    "n_unmapped",
    "n_collisions",
]


def _find_symbol_col(var: pd.DataFrame | None) -> str:
    if not isinstance(var, pd.DataFrame) or var.empty:
        return ""
    by_low = {str(c).lower(): str(c) for c in var.columns}
    for want in _SYMBOL_COL_PRIORITY:
        if want in by_low:
            return by_low[want]
    return ""


def detect_symbol_conflicts(
    items: Sequence[Any],
    labels: Sequence[str],
    *,
    shared_ids: set[str] | None = None,
) -> pd.DataFrame:
    """Detect features whose deposited gene symbol disagrees across units."""
    empty = pd.DataFrame(columns=["gene_id", "symbols", "units"])
    if len(items) < 2:  # noqa: PLR2004
        return empty
    entries: list[tuple[str, pd.Series]] = []
    for item, lbl in zip(items, labels, strict=True):
        var = item.var
        scol = _find_symbol_col(var)
        if not scol:
            continue
        ids = (
            var["gene_id"].astype(str)
            if "gene_id" in var.columns
            else pd.Series(var.index.astype(str), index=var.index)
        )
        syms = var[scol].astype("string").str.strip()
        syms = syms.mask(syms.eq(""))
        s = pd.Series(syms.to_numpy(), index=pd.Index(ids.to_numpy()))
        s = s[~s.index.duplicated(keep="first")]
        entries.append((str(lbl), s))
    if len(entries) < 2:  # noqa: PLR2004
        return empty

    common_idx = entries[0][1].index
    for _, s in entries[1:]:
        common_idx = common_idx.intersection(s.index)
    if shared_ids is not None:
        common_idx = common_idx[common_idx.isin(shared_ids)]
    if len(common_idx) == 0:
        return empty

    aligned = pd.DataFrame(
        {lbl: s.reindex(common_idx).to_numpy() for lbl, s in entries},
        index=common_idx,
    )
    # pd.NA has no truth value
    arr = aligned.astype(object).where(aligned.notna(), None).to_numpy(dtype=object)
    n_rows, n_cols = arr.shape
    ref = arr[:, 0].copy()
    conflict = np.zeros(n_rows, dtype=bool)
    for j in range(1, n_cols):
        col_j = arr[:, j]
        ref_na = pd.isna(ref)
        col_na = pd.isna(col_j)
        fill = ref_na & ~col_na
        if fill.any():
            ref[fill] = col_j[fill]
        diff = ~pd.isna(ref) & ~col_na & (col_j != ref)
        if diff.any():
            conflict |= diff
    if not conflict.any():
        return empty

    lbls = [lbl for lbl, _ in entries]
    rows: list[dict[str, str]] = []
    for r in np.flatnonzero(conflict):
        by_sym: dict[str, list[str]] = {}
        for j, val in enumerate(arr[r]):
            if not pd.isna(val):
                by_sym.setdefault(str(val), []).append(lbls[j])
        rows.append(
            {
                "gene_id": str(common_idx[r]),
                "symbols": " vs ".join(f"'{s}'" for s in by_sym),
                "units": "; ".join(
                    f"{s}: {','.join(us[:3])}" for s, us in by_sym.items()
                ),
            }
        )
    return pd.DataFrame(rows, columns=["gene_id", "symbols", "units"])


def init_gene_provenance(items: Sequence[Any], labels: Sequence[str]) -> dict[str, Any]:
    """Record per-sample gene-name provenance before the rename."""
    frames: list[pd.DataFrame] = []
    prior_conflicts: list[pd.DataFrame] = []
    for item, lbl in zip(items, labels, strict=True):
        existing = None
        if hasattr(item, "uns") and isinstance(item.uns, dict):
            existing = item.uns.get("seqout_gene_provenance")
        elif hasattr(item, "gene_provenance"):
            existing = item.gene_provenance
        if (
            isinstance(existing, dict)
            and isinstance(existing.get("per_sample"), pd.DataFrame)
            and not existing["per_sample"].empty
        ):
            frames.append(existing["per_sample"].copy())
            sc = existing.get("symbol_conflicts")
            if isinstance(sc, pd.DataFrame) and not sc.empty:
                prior_conflicts.append(sc.copy())
            continue
        var = item.var
        ids = [str(x) for x in var.index]
        ns = classify_feature_namespace(ids)
        sym_col = _find_symbol_col(var)
        samp = (
            getattr(item, "member_id", None)
            or getattr(item, "accession", None)
            or str(lbl)
        )
        src = "already_symbols" if ns in ("HGNC symbol", "MGI symbol") else "kept_ids"
        frames.append(
            pd.DataFrame(
                [
                    {
                        "unit": str(lbl),
                        "sample": str(samp),
                        "original_namespace": ns,
                        "final_namespace": ns,
                        "source": src,
                        "symbol_column": sym_col,
                        "species": "",
                        "release": "",
                        "assembly": "",
                        "annotation_source": "",
                        "n_features": len(ids),
                        "n_mapped": 0,
                        "n_unmapped": len(ids),
                        "n_collisions": _count_duplicate_symbols(ids, var),
                    }
                ],
                columns=_PER_SAMPLE_COLS,
            )
        )
    per_sample = (
        pd.concat(frames, ignore_index=True)
        if frames
        else pd.DataFrame(columns=_PER_SAMPLE_COLS)
    )
    conflicts = detect_symbol_conflicts(items, labels)
    if prior_conflicts:
        conflicts = (
            pd.concat([*prior_conflicts, conflicts], ignore_index=True)
            .drop_duplicates(subset=["gene_id"])
            .reset_index(drop=True)
        )
    return {
        "per_sample": per_sample,
        "features": pd.DataFrame(
            columns=["original", "input", "name", "row_name", "status"]
        ),
        "symbol_conflicts": conflicts,
        "annotation": {
            "species": "",
            "release": "",
            "assembly": "",
            "source": "",
            "supplied_mapping": False,
        },
    }


def finalize_gene_provenance(
    prov: dict[str, Any],
    original_ids: Sequence[str],
    final_ids: Sequence[str],
    resolved_names: Sequence[str],
    status: Sequence[str],
    source_label: str,
    *,
    symbol_col: str = "",
    annotation: dict[str, Any] | None = None,
    failed: bool = False,
) -> dict[str, Any]:
    """Complete the provenance after the rename, or when the IDs are kept."""
    orig = [str(x) for x in original_ids]
    fin = [str(x) for x in final_ids]
    res = [str(x) for x in resolved_names]
    st = [str(x) for x in status]
    final_ns = classify_feature_namespace(fin)
    n_mapped = sum(s in ("mapped", "corrected") for s in st)
    n_unmapped = len(st) - n_mapped
    n_collisions = sum(a != b for a, b in zip(fin, res, strict=True))

    ps = prov["per_sample"].copy()
    if not ps.empty:
        ps["final_namespace"] = final_ns
        sources: list[str] = []
        for own_col in ps["symbol_column"].astype(str):
            if failed:
                sources.append("failed")
            elif source_label == "file_column":
                if own_col:
                    sources.append(f"file_column:{own_col}")
                elif symbol_col:
                    sources.append(f"file_column:{symbol_col} (inherited)")
                else:
                    sources.append("file_column")
            else:
                sources.append(source_label)
        ps["source"] = sources
        if annotation:
            ps["species"] = str(annotation.get("species") or "")
            ps["release"] = str(annotation.get("release") or "")
            ps["assembly"] = str(annotation.get("assembly") or "")
            ps["annotation_source"] = str(annotation.get("source") or "")
        ps["n_mapped"] = int(n_mapped)
        ps["n_unmapped"] = int(n_unmapped)
        ps["n_collisions"] = int(n_collisions)

    ann = {
        "species": str((annotation or {}).get("species") or ""),
        "release": str((annotation or {}).get("release") or ""),
        "assembly": str((annotation or {}).get("assembly") or ""),
        "source": str((annotation or {}).get("source") or source_label),
        "supplied_mapping": bool((annotation or {}).get("supplied_mapping", False)),
    }
    return {
        "per_sample": ps,
        "features": pd.DataFrame(
            {
                "original": orig,
                "input": orig,
                "name": res,
                "row_name": fin,
                "status": st,
            }
        ),
        "symbol_conflicts": prov.get(
            "symbol_conflicts", pd.DataFrame(columns=["gene_id", "symbols", "units"])
        ),
        "annotation": ann,
    }


def gene_provenance(obj: Any, *, per_sample: bool = False) -> Any:
    """
    Return the gene-name provenance stored on an AnnData or CountMatrix.

    Args:
        obj: An `AnnData`, `DeseqDataSet`, or `CountMatrix` produced by seqout.
        per_sample: Return only the per-sample DataFrame. False returns a dict
            with `per_sample`, `features`, `symbol_conflicts` and `annotation`.

    """
    prov = None
    if hasattr(obj, "uns") and isinstance(obj.uns, dict):
        prov = obj.uns.get("seqout_gene_provenance")
    elif hasattr(obj, "gene_provenance"):
        prov = obj.gene_provenance
    elif isinstance(obj, dict):
        if "seqout_gene_provenance" in obj:
            prov = obj["seqout_gene_provenance"]
        elif "per_sample" in obj:
            prov = obj
    if prov is None:
        msg = "object carries no seqout_gene_provenance"
        raise KeyError(msg)
    return prov["per_sample"] if per_sample else prov
