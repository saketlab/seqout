"""
Choose the search endpoint and local result work.

Date bounds and sort apply locally for structured search.
Filters with conflicting endpoint meanings are rejected.
"""

from __future__ import annotations

import itertools
import re
import warnings
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from seqout.models.api_models import (
    SearchParams,
    SearchResult,
    StructuredSearchParams,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

# defined here to avoid the client/import cycle
SearchParamsType = SearchParams | StructuredSearchParams

# full-text-only fields. exclude_ontology belongs here because expansion does.
FULLTEXT_ONLY = frozenset(
    {
        "db",
        "library_source",
        "date_from",
        "date_to",
        "exclude_ontology",
        "long_read",
        "case_sensitive",
    }
)

# applied locally when structured filters choose the structured endpoint
# updated_at matches the full-text endpoint's date field
LOCAL_FILTERS = frozenset({"date_from", "date_to"})

# structured-only filters (source is translated from db)
STRUCTURED_ONLY = frozenset(
    {
        "assay_l1",
        "assay_l2",
        "geo_country",
        "geo_country_code",
        "geo_country_code_iso2",
        "geo_city",
        "geo_state",
        "geo_district",
        "geo_postcode",
        "geo_lat",
        "geo_lng",
        "geo_radius_km",
        "published_after",
        "published_before",
        "pub_date_after",
        "pub_date_before",
        "sample_tissue",
        "sample_disease",
        "sample_cell_type",
    }
)

# Unsupported filters with replacement guidance
REMOVED = {
    "year_from": (
        "bounded the publication year on one endpoint and the last-updated "
        "year on the other. Use date_from for the record's date, or "
        "published_after for the study's release date."
    ),
    "year_to": (
        "bounded the publication year on one endpoint and the last-updated "
        "year on the other. Use date_to for the record's date, or "
        "published_before for the study's release date."
    ),
    "center": (
        "is ignored by the full-text search. Every result row carries "
        "center_name; filter the results on that instead."
    ),
}

# server boolean trigger: grouping, quotes, wildcard, or uppercase operator
_BOOLEAN = re.compile(r'[()"*]|\b(?:OR|AND|NOT)\b')


def is_boolean_query(q: str | None) -> bool:
    """Whether the server reads this query as a boolean expression."""
    return bool(q) and bool(_BOOLEAN.search(q))


@dataclass
class SearchPlan:
    """Search request plus local filtering or sorting work."""

    params: SearchParamsType
    structured_endpoint: bool = False
    date_from: str | None = None
    date_to: str | None = None
    sortby: str | None = None
    order: str = "desc"

    @property
    def has_local_work(self) -> bool:
        """Whether all pages must be read before a limit applies."""
        return any((self.date_from, self.date_to, self.sortby))


def plan_search(
    q: str | None = None,
    /,
    sortby: str | None = None,
    order: str = "desc",
    structured: bool | None = None,
    *,
    expand: bool = True,
    **filters: Any,
) -> SearchPlan:
    """
    Build the endpoint request plus local work.

    `expand=False` uses exact terms through the server's `structured` wire flag.
    `exclude_ontology` removes selected ontology sources from expansion.
    `case_sensitive=True` keeps matches with the query words in the exact case.
    """
    filters = {k: v for k, v in filters.items() if v is not None}
    _reject_removed(filters)

    narrowed = bool(STRUCTURED_ONLY & filters.keys())
    if not narrowed:
        if "source" in filters:  # the two names mean the same archive
            filters["db"] = filters.pop("source")
        return SearchPlan(
            params=SearchParams(
                q=q,
                sortby=sortby,
                order=order,
                # one wire flag covers expansion off and exact-term requests
                structured=structured or (not expand) or None,
                **filters,
            )
        )

    # structured endpoint uses exact terms, so reject full-text-only switches below

    _reject_boolean(q, structured, filters)
    _reject_unanswerable(filters)
    if "db" in filters:
        filters["source"] = filters.pop("db")
    local = {k: filters.pop(k) for k in LOCAL_FILTERS & filters.keys()}

    return SearchPlan(
        params=StructuredSearchParams(q=q, **filters),
        structured_endpoint=True,
        date_from=local.get("date_from"),
        date_to=local.get("date_to"),
        sortby=sortby,
        order=order,
    )


def apply_plan(results: Iterable[SearchResult], plan: SearchPlan) -> list[SearchResult]:
    """Apply the day bounds and the sort that the endpoint cannot."""
    rows = list(results)
    if plan.date_from or plan.date_to:
        rows = [
            r
            for r in rows
            if _within(r.published_at or r.updated_at, plan.date_from, plan.date_to)
        ]
    if plan.sortby:
        rows.sort(key=_sort_key(plan.sortby), reverse=plan.order == "desc")
    return rows


def microbe_state(client: Any, accession: str) -> str | None:
    """
    Say "found" or "none" for a study whose reads were screened.

    None means not screened, which rules nothing out.
    """
    summary = client.fetch_single_cell_summary(accession)
    row = summary.root[0] if summary.root else None
    if row is None or not row.microbe_measured:
        return None
    hits = (row.n_viral_organisms or 0) + (row.n_bacterial_organisms or 0)
    return "found" if hits else "none"


# ponytail: one lookup per study caps the scan; a /search filter removes both
MICROBE_SCAN = 200
_LOOKUPS = 8


def by_microbes(
    client: Any, results: Iterable[SearchResult], want: str
) -> Iterator[SearchResult]:
    """
    Keep the studies in the wanted screening state, _LOOKUPS at a time.

    Reads the first MICROBE_SCAN results at most and warns when more remain.
    """
    if want not in ("found", "none"):
        msg = f'microbes must be "found" or "none", not {want!r}'
        raise ValueError(msg)
    rest = iter(results)
    head = itertools.islice(rest, MICROBE_SCAN)
    # (row, lookup) in result order; a new lookup starts when the oldest ends
    window: deque[tuple[SearchResult, Future[str | None]]] = deque()

    def oldest() -> list[SearchResult]:
        row, lookup = window.popleft()
        return [row] if lookup.result() == want else []

    pool = ThreadPoolExecutor(max_workers=_LOOKUPS)
    try:
        for row in head:
            window.append((row, pool.submit(microbe_state, client, row.accession)))
            if len(window) == _LOOKUPS:
                yield from oldest()
        while window:
            yield from oldest()
    finally:
        # a caller that has enough rows must not wait for the open lookups
        pool.shutdown(wait=False, cancel_futures=True)
    if next(rest, None) is not None:
        warnings.warn(
            f"Stopped after {MICROBE_SCAN} results. "
            "Narrow the query to check the rest.",
            stacklevel=2,
        )


def keep_studies(
    client: Any,
    results: Iterable[SearchResult],
    *,
    single_cell: bool = False,
    microbes: str | None = None,
) -> Iterable[SearchResult]:
    """Apply the filters that read the returned rows, the cheap one first."""
    if single_cell:
        results = (r for r in results if r.is_single_cell)
    if microbes:
        results = by_microbes(client, results, microbes)
    return results


def _within(
    record_date: str | None, date_from: str | None, date_to: str | None
) -> bool:
    if not record_date:
        return False
    day = record_date[:10]
    if date_from and day < date_from:
        return False
    return not (date_to and day > date_to)


def _sort_key(sortby: str) -> Callable[[SearchResult], Any]:
    if sortby == "citations":
        return lambda r: r.citation_count or 0
    if sortby == "journal":
        return lambda r: r.journal or ""
    return lambda r: r.published_at or r.updated_at or ""  # year


def _reject_removed(filters: dict[str, Any]) -> None:
    for name, why in REMOVED.items():
        if name in filters:
            msg = f"{name} {why}"
            raise ValueError(msg)


def _reject_unanswerable(filters: dict[str, Any]) -> None:
    clash = FULLTEXT_ONLY - LOCAL_FILTERS - {"db"}
    bad = sorted(clash & filters.keys())
    if not bad:
        return
    with_ = sorted(STRUCTURED_ONLY & filters.keys())
    msg = (
        f"{', '.join(bad)} cannot be combined with {', '.join(with_)}: "
        f"no search answers both. Drop one of them."
    )
    raise ValueError(msg)


def _reject_boolean(
    q: str | None, structured: bool | None, filters: dict[str, Any]
) -> None:
    if not (structured or is_boolean_query(q)):
        return
    with_ = sorted(STRUCTURED_ONLY & filters.keys())
    msg = (
        f"a boolean query cannot be combined with {', '.join(with_)}: only the "
        'full-text search reads (), "", * and OR/AND/NOT, and the other one '
        "would read them as words. Drop the filter, or write the query as "
        "plain text."
    )
    raise ValueError(msg)
