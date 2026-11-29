"""
Sample-cohort filter names validated before requests, and cohort helpers.

Unknown filters fail locally because the server drops them silently.
"""

from __future__ import annotations

import difflib
import re
from typing import TYPE_CHECKING, Any, get_args

import pandas as pd

from seqout.models.cohort_models import SINGLE_CELL_FIELD_NAMES, MicrobeDetection

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

COHORT_FILTERS = frozenset(
    {
        # substring matching: "liver" matches "liver, left lobe"
        "tissue",
        "disease",
        "cell_type",
        "assay",
        "assay_category",
        "phenotype",
        "treatment",
        "development_stage",
        "sample_type",
        "genetic_modification",
        "strain",
        "cell_line",
        "ethnicity",
        "tissue_primary_site",
        # exact matching: "male" does not match "female"
        "organism",
        "sex",
        "taxid",
        "study_accession",
        # ontology CURIE, expanded through the graph unless told otherwise
        "disease_ontology_id",
        "tissue_ontology_id",
        "cell_type_ontology_id",
        "assay_ontology_id",
        "development_stage_ontology_id",
        # range filters require recorded values: age_min_years=0 means recorded age
        "age_min_years",
        "age_max_years",
        "min_cell_count",
        "max_cell_count",
        "min_gene_count",
        "max_gene_count",
        # read-derived, from the Pentimento screen of the reads
        "has_matrix",
        "single_cell_only",
        "hpv_type",
        "microbe",
        "microbe_class",
        "microbe_min_breadth",
        "microbe_min_kmer_mass",
        "microbe_validated_only",
        "microbe_tier",
        "microbe_exclude_background",
    }
)

SORTABLE = ("sample", "study_accession", "age_days", "cell_count", "gene_count")

# /samples/search caps a page at 500 rows.
PAGE = 500


def check_names(
    given: Iterable[str], allowed: Iterable[str], noun: str, see: str
) -> None:
    """Refuse a filter name an endpoint does not have, and suggest the real one."""
    known = sorted(allowed)
    unknown = sorted(set(given) - set(known))
    if not unknown:
        return
    near = [m for name in unknown for m in difflib.get_close_matches(name, known, n=2)]
    msg = f"unknown {noun}(s): {', '.join(unknown)}."
    if near:
        msg += f" Did you mean {', '.join(dict.fromkeys(near))}?"
    msg += f" See {see} for the filters."
    raise ValueError(msg)


def check_filters(filters: dict[str, Any]) -> None:
    """Refuse a filter the cohort search does not have, and suggest the real one."""
    check_names(filters, COHORT_FILTERS, "sample filter", "help(sq.sample_search)")


SINGLE_CELL_ROUTES = ("assay", "flag", "either")

# the assay spellings that mean single-cell or single-nucleus
SC_ASSAY = re.compile(
    # a bare sc|sn also matches "transcription"
    r"\b(sc|sn)[- ]?(rna|atac|dna|multiome|nome|nmt|chip|cut|bs|mc|hi-?c|"
    r"tcr|bcr|vdj)|\bsci-|single.?(cell|nucleus|nuclei)|10x|chromium|"
    "smart.?seq|drop.?seq|visium|slide.?seq|"
    "cel.?seq|cite.?seq|mars.?seq|in.?drop|split.?seq|rhapsody|multiome",
    re.IGNORECASE,
)


def is_single_cell(sample: Any, how: str) -> bool:
    """Call one cohort sample single-cell by its assay text. "either" adds the flag."""
    text = f"{sample.assay} {sample.assay_ontology_name}"
    return SC_ASSAY.search(text) is not None or (
        how == "either" and sample.assay_is_single_cell is True
    )


DETECTION_COLUMNS = ("organism", "class", "kingdom", "breadth_frac", "kmer_mass")

_DTYPES = {bool: "boolean", int: "Int64", float: "float64"}

# typed from the model microbes() returns. Any other field stays as sent
DETECTION_DTYPES = {
    name: _DTYPES[t]
    for name, field in MicrobeDetection.model_fields.items()
    for t in get_args(field.annotation)
    if t in _DTYPES
}


def _scalar(value: Any) -> Any:
    """Keep one value. A missing or many-valued field becomes None."""
    if value is None or isinstance(value, (list, tuple, dict)):
        return None
    return value


def _field(rows: Any, name: str) -> Any:
    """Read a CohortSample field, under the name SingleCellSample gives it if absent."""
    value = rows.get(name)
    return rows.get(SINGLE_CELL_FIELD_NAMES[name]) if value is None else value


def _sample_microbes(samples: Any) -> list[tuple[Any, list[dict] | None]]:
    """Pair each sample's accession with its detections, from rows or a frame."""
    if isinstance(samples, pd.DataFrame):
        detections = _field(samples, "microbes")
        if detections is None:
            return []
        names = _field(samples, "sample")
        names = [None] * len(samples) if names is None else names
        return list(zip(names, detections, strict=True))
    rows = [s if isinstance(s, dict) else vars(s) for s in samples]
    return [(_field(r, "sample"), _field(r, "microbes")) for r in rows]


def microbe_detections(
    samples: Any,
    *,
    validated_only: bool = False,
    columns: Sequence[str] = DETECTION_COLUMNS,
) -> pd.DataFrame:
    """
    Flatten a cohort's or study's microbe detections into one row per detection.

    Each row is one (sample, organism, run) the Pentimento screen found. Works
    on both `sample_search(microbe=...)` results (which carry `microbes`) and
    `single_cell(accession)` results (which carry `detections`).

    Args:
        samples: A `sample_search` or `single_cell` result, its `to_df()`, or
            its rows.
        validated_only: Keep only detections that pass the stored gates.
        columns: Detection fields to keep beside `sample`.

    Raises:
        ValueError: When no sample carries a `microbes` or `detections` field.

    """
    pairs = _sample_microbes(samples)
    if pairs and all(m is None for _, m in pairs):
        msg = (
            "samples carry no microbes or detections field. sample_search adds "
            "one when a microbe* filter is given, e.g. sample_search(microbe='HPV'), "
            "and single_cell(accession) carries per-sample detections."
        )
        raise ValueError(msg)
    rows = []
    for sample, detections in pairs:
        for d in detections or []:
            if validated_only and not (
                d.get("is_validated_viral") is True
                or d.get("is_validated_bacterial") is True
            ):
                continue
            rows.append({"sample": sample, **{c: _scalar(d.get(c)) for c in columns}})
    out = pd.DataFrame(rows, columns=["sample", *columns])
    for c, dtype in DETECTION_DTYPES.items():
        if c in out:
            out[c] = pd.to_numeric(out[c], errors="coerce").astype(dtype)
    return out
