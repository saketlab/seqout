import contextlib
import datetime
import functools
import itertools
import logging
import math
import warnings
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import (
    Future,
    ThreadPoolExecutor,
    as_completed,
)
from pathlib import Path
from typing import Any, Literal, NoReturn, Self, TypeVar
from urllib.parse import quote

import pandas as pd
import requests

from seqout.cohort import PAGE as COHORT_PAGE
from seqout.cohort import (
    SINGLE_CELL_ROUTES,
    SORTABLE,
    check_filters,
    check_names,
    is_single_cell,
)
from seqout.constants import (
    API_BASE_URL,
    DEFAULT_DOWNLOAD_CHUNK_SIZE,
    DEFAULT_MAX_WAIT,
    DEFAULT_NUM_RETRIES,
    DEFAULT_REQ_TIMEOUT,
    ENRICHED_COLUMNS,
)
from seqout.dataset import (
    _EXP_PREFIXES,
    _GEO_PREFIXES,
    _RUN_PREFIXES,
    _SAMPLE_PREFIXES,
    _STUDY_PREFIXES,
    ShortNames,
)
from seqout.exception import SeqoutError
from seqout.helpers import (
    _download_file,
    _send_req,
    download_all,
    encode_params,
)
from seqout.models.api_models import (
    AccessionClassification,
    AuthorProjectsResponse,
    BamFile,
    BamFiles,
    BamsResponse,
    BioprojectResolution,
    ConvertAccessionsResponse,
    ConvertedAccession,
    ConvertedAccessions,
    ExperimentRunsResponse,
    ExperimentSampleList,
    GeoSampleDetailedMetadata,
    LastUpdated,
    LastUpdatedResponse,
    LastUpdatedSource,
    OntologyHit,
    OntologySearchResult,
    OntologyTerm,
    ProjectCrossReferenceList,
    ProjectCrossReferenceResponse,
    ProjectLLMEnrichedSampleMetadataResponse,
    ProjectLLMEnrichedSampleMetadataResults,
    ProjectMetadataResult,
    ProjectSummaryResult,
    ProjectSummaryResultList,
    PublicationLookupResult,
    SampleDetailedMetadata,
    SampleMetadataResult,
    SearchCorrection,
    SearchParams,
    SearchResponse,
    SearchResult,
    SearchResults,
    SearchTotal,
    SimilarStudies,
    SimilarStudiesResponse,
    StructuredSearchParams,
    StudyExperimentsResults,
    StudyRunsResponse,
    StudyRunsResult,
    StudyRunsResults,
    SupplementaryFilesResult,
)
from seqout.models.cohort_models import (
    Cohort,
    CohortResponse,
    CohortSample,
    Microbes,
    MicrobesResponse,
    SingleCellResponse,
    SingleCellSamples,
    SingleCellStudy,
)
from seqout.models.country_models import (
    CountryFacetValue,
    CountryProjects,
    CountryProjectsResponse,
    CountrySummary,
)
from seqout.models.disease_models import (
    DISEASE_CURATED_COLLECTIONS,
    DiseaseAliasResponse,
    DiseaseAliasResults,
    DiseaseFacetValue,
    DiseaseProjects,
    DiseaseProjectsResponse,
    DiseaseSummary,
    DiseaseTermProjects,
    DiseaseTermProjectsResponse,
    OntologyTermSummary,
)
from seqout.models.longread_models import (
    LongreadChemistryResponse,
    LongreadFacetValue,
    LongreadProjects,
    LongreadProjectsResponse,
    LongreadRun,
    LongreadSummary,
)
from seqout.models.models import Facets, FacetValue
from seqout.models.parquet_models import Study
from seqout.models.pentimento_models import (
    SingleCellCorpusStudies,
    SingleCellCorpusStudy,
    SingleCellStatus,
    SingleCellStatusResult,
    SingleCellStudiesResponse,
    SingleCellStudySummary,
    SingleCellStudySummaryResult,
    TissueMicrobeRates,
    TissueMicrobesResponse,
)
from seqout.models.perturbation_models import (
    PerturbationFacetValue,
    PerturbationProjects,
    PerturbationProjectsResponse,
    PerturbationSummary,
)
from seqout.models.search_models import (
    AssayFiltersResponse,
    AssayValue,
    AssayValues,
    EnrichedColumns,
    EnrichedColumnValuesResponse,
    EnrichedStatsResponse,
    FilterValues,
    FilterValuesResponse,
    Organism,
    Organisms,
    OrganismsResponse,
    PlatformCounts,
    PlatformsResponse,
    SearchFacetCounts,
    SearchFacetsResponse,
    SearchFacetValue,
    SearchInvestigators,
    SearchInvestigatorsResponse,
    SearchSuggestions,
    SearchSuggestResponse,
)
from seqout.models.singlecell_models import (
    SingleCellFacetValue,
    SingleCellProjects,
    SingleCellProjectsResponse,
    SingleCellSummary,
)
from seqout.models.spatial_models import (
    SpatialFacetValue,
    SpatialProjects,
    SpatialProjectsResponse,
    SpatialSummary,
)
from seqout.models.tissue_models import (
    TissueFacetValue,
    TissueProjects,
    TissueProjectsResponse,
)
from seqout.ontology_match import (
    MAX_LENGTH,
    best,
    check_ontology,
    contradicts,
    ids_in,
    named_by,
    normalise,
    reductions,
    similarity,
)
from seqout.search_plan import SearchPlan, apply_plan, keep_studies, plan_search
from seqout.utils import (
    StudyRunDownloadMode,
    _md5_by_url,
    _normalize_country_alpha2,
    _normalize_num_workers,
    _normalize_url,
    _run_files_to_fetch,
    _url_destinations,
    resolve_publication_id,
)

logger = logging.getLogger(__name__)

_NOT_FOUND = 404

# /project/{acc}/single-cell caps a page at 1000 rows.
PENTIMENTO_PAGE = 1000

# every collection's /projects endpoint caps a page at 200 rows
COLLECTION_PAGE = 200

SearchParamsType = SearchParams | StructuredSearchParams
T = TypeVar("T")

# refuse rather than clamp: a clamped result looks complete
FILTER_LIMIT_MAX = 5000

# /single-cell/studies caps a page at 1000 rows.
SINGLE_CELL_STUDIES_PAGE = 1000

# None leaves filtering to require_matrix
_SINGLE_CELL_KINDS: dict[str, frozenset[str] | None] = {
    "any": None,
    "matrix": None,
    "both": frozenset({"matrix_and_reads", "matrix_reads_unscanned"}),
    "fastq": frozenset({"matrix_and_reads", "matrix_reads_unscanned", "reads_only"}),
}


def _parquet_only(method: str, reason: str) -> NoReturn:
    """Raise because method reads the Parquet dump."""
    msg = (
        f"{method} reads the Parquet dump; this client is REST. {reason} "
        f"Open a Parquet client for it: connect('parquet')."
    )
    raise SeqoutError(msg)


def _term_segment(term: str) -> str:
    """Percent-encode a free-text ontology term for a path segment."""
    # terms routinely carry spaces and punctuation ("fatty liver disease")
    return quote(term.strip(), safe="")


def _disease_segment(collection: str) -> tuple[str, bool]:
    """Return the path segment for a disease collection, and if it is curated."""
    canon = collection.strip().lower()
    if canon in DISEASE_CURATED_COLLECTIONS:
        return canon, True
    return _term_segment(collection), False


def _check_limit(limit: int, most: int = FILTER_LIMIT_MAX) -> int:
    """Refuse a limit past the server's ceiling before it answers 422."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= most:
        msg = f"limit must be one whole number between 1 and {most}, not {limit!r}."
        raise ValueError(msg)
    return limit


# POST /convert accepts at most 200 accessions per call.
CONVERT_BATCH = 200
# /stats/enriched/{column} caps top values at 100.
ENRICHED_LIMIT_MAX = 100
# /search/investigators caps rows at 200.
INVESTIGATOR_LIMIT_MAX = 200
# /project/{acc}/similar caps neighbours at 100.
SIMILAR_LIMIT_MAX = 100
_CONVERT_DBS = frozenset(
    {"geo", "sra", "ena", "dra", "arrayexpress", "gsa", "gea", "bioproject"}
)
_INVESTIGATOR_FILTERS = frozenset(
    {
        "organism",
        "library_strategy",
        "library_source",
        "instrument_model",
        "platform",
        "journal",
        "year_from",
        "year_to",
    }
)
_MICROBE_COHORTS = frozenset({"human", "mouse", "all"})


def _unique_bam_names(bams: list[BamFile]) -> list[str]:
    """Submitters name their own files, so two runs can send the same name."""
    names = [b.filename or f"{b.run_accession}.bam" for b in bams]
    seen = Counter(names)
    return [
        f"{b.run_accession}_{name}" if seen[name] > 1 and b.run_accession else name
        for b, name in zip(bams, names, strict=True)
    ]


def _ontology_ids(
    term: OntologyTerm | None, ontology: str | None, *, use_synonyms: bool
) -> str | None:
    """Take the CURIEs for one label: its own, or its synonyms' when it has none."""
    if term is None:
        return None
    xrefs = list(term.xrefs)
    if not xrefs and use_synonyms:
        xrefs = [x for s in term.synonyms for x in s.xrefs]
    return ",".join(dict.fromkeys(ids_in(xrefs, ontology))) or None


def _match_label(
    label: str,
    ontology: str | None,
    min_score: float,
    fetch_term: Callable[[str], OntologyTerm | None],
    search: Callable[[str], list[dict[str, Any]]],
) -> dict[str, Any]:
    """Take one label through the three steps: as typed, rewritten, name search."""
    query = normalise(label)
    row = {"label": label, "query": query}
    # the server refuses a longer term, and no cell type is that long
    if not query or max(len(label), len(query)) > MAX_LENGTH:
        return row | {"match": None}
    tries = [("exact", label)]
    if query != label.lower():
        tries.append(("normalised", query))
    for kind, text in tries:
        term = fetch_term(text)
        if term is None or any(contradicts(query, s.name) for s in term.synonyms):
            continue
        if ids := ids_in(term.xrefs, ontology):
            return row | {
                "id": ",".join(ids),
                "name": term.name,
                "match": kind,
                "score": 1.0,
            }

    found = best(query, search(query), ontology, min_score)
    if found:
        return row | found | {"match": "fuzzy"}
    # the remainder must be a term word for word: "proliferating cell" names none
    for reduced, terms in reductions(query, search):
        found = named_by(reduced, terms, ontology)
        if found:
            score = round(similarity(query, found["name"]), 3)
            return row | found | {"match": "partial", "score": score}
    return row | {"match": None}


def _as_plan(
    params: SearchParamsType | str | None, filters: dict[str, Any]
) -> SearchPlan:
    """
    Build a SearchPlan from a query or params object plus keyword filters.

    Bare strings use plan_search. Hand-built params are sent as provided.
    """
    if isinstance(params, str):
        return plan_search(params, **filters)
    if params is None:
        return plan_search(None, **filters)
    return SearchPlan(
        params=params, structured_endpoint=isinstance(params, StructuredSearchParams)
    )


class SeqoutAPIClient(ShortNames):
    def __init__(
        self,
        base_url: str = API_BASE_URL,
        timeout: int = DEFAULT_REQ_TIMEOUT,
        num_retries: int = DEFAULT_NUM_RETRIES,
        max_wait: int = DEFAULT_MAX_WAIT,
    ) -> None:
        """Set the base URL, the request timeout, and the retry count and wait."""
        self._base_url = base_url
        self._timeout = timeout
        self._num_retries = num_retries
        self._max_wait = max_wait

        self._req_builder = functools.partial(
            _send_req,
            timeout=self._timeout,
            num_retries=self._num_retries,
            max_wait=self._max_wait,
        )
        self._downloader = functools.partial(
            _download_file,
            num_retries=self._num_retries,
            timeout=self._timeout,
            max_wait=self._max_wait,
        )

        self._sender = functools.partial(
            self._req_builder,
            method="GET",
        )
        self._poster = functools.partial(
            self._req_builder,
            method="POST",
        )

    def _get(self, **kwargs: Any) -> Any:
        """GET through the sender, the one place query values are encoded."""
        if kwargs.get("params") is not None:
            kwargs["params"] = encode_params(kwargs["params"])
        return self._sender(**kwargs)

    # /search/facets counts the same match set, and its q is required, so a
    # filter-only search has no cheap total. Everything else it takes is a
    # subset of SearchParams.
    _COUNTABLE = frozenset(
        {
            "q",
            "db",
            "structured",
            "exclude_ontology",
            "case_sensitive",
            "organism",
            "country",
            "library_strategy",
            "library_source",
            "instrument_model",
            "platform",
            "journal",
            "multi_platform",
        }
    )

    # /search/facets ignores date_from/date_to and long_read times it out
    _UNCOUNTABLE = frozenset({"long_read", "date_from", "date_to"})

    # /search/facets bounds by year_*, not date_*
    FACET_FILTERS = (_COUNTABLE - {"q", "structured", "exclude_ontology"}) | {
        "year_from",
        "year_to",
    }

    def _search_total(self, params: SearchParamsType) -> int | None:
        """Count matches exactly when /search/facets can answer cheaply."""
        if isinstance(params, StructuredSearchParams):
            return None
        sent = params.model_dump(exclude_none=True, by_alias=True)
        if not sent.get("q") or sent.keys() & self._UNCOUNTABLE:
            return None
        try:
            return self._get(
                url=f"{self._base_url}/search/facets",
                params={k: v for k, v in sent.items() if k in self._COUNTABLE},
                response_model=SearchTotal,
            ).total
        except Exception:
            return None  # Continue the search if the count fails.

    def _fetch_search_page(
        self,
        params: SearchParamsType,
    ) -> SearchResponse:
        is_structured = isinstance(params, StructuredSearchParams)
        params_dict = (
            None
            if params is None
            else params.model_dump(exclude_none=True, by_alias=True)
        )

        return self._get(
            url=f"{self._base_url}/search"
            if not is_structured
            else f"{self._base_url}/search/structured",
            params=params_dict,
            response_model=SearchResponse,
        )

    def _iter_search_pages(
        self,
        params: SearchParamsType,
        first: SearchResponse | None = None,
    ) -> Iterator[SearchResult]:
        # Reuse page 0 when a caller already fetched its spelling correction.
        response = first if first is not None else self._fetch_search_page(params)
        while True:
            yield from response.results

            if not response.results or not response.next_cursor:
                break

            update = {"cursor_acc": response.next_cursor.accession}
            if response.next_cursor.sort_value is not None:
                update["cursor_sort"] = response.next_cursor.sort_value
            else:
                update["cursor_rank"] = response.next_cursor.rank
            params = params.model_copy(update=update)
            response = self._fetch_search_page(params)

    def _walk_pages(
        self,
        url: str,
        params: dict[str, Any],
        response_model: type[Any],
        *,
        limit: int | None,
        offset: int = 0,
        keyset: bool = False,
        keep: Callable[[Any], bool] | None = None,
    ) -> tuple[list[Any], int]:
        """Walk a `/projects` endpoint by offset or `next_cursor` to `limit` rows."""
        rows: list[Any] = []
        total = 0
        at: dict[str, Any] = (
            {"cursor_sort": None, "cursor_acc": None} if keyset else {"offset": offset}
        )
        # results arrive in sort order, so later pages cannot outrank kept rows
        while limit is None or len(rows) < limit:
            # a local filter makes the kept count unknown, so read whole pages
            want = COLLECTION_PAGE
            if limit is not None and keep is None:
                want = min(limit - len(rows), COLLECTION_PAGE)
            page = self._get(
                url=url,
                params={**params, **at, "limit": want},
                response_model=response_model,
            )
            total = page.total
            rows.extend(page.results if keep is None else filter(keep, page.results))
            if keyset:
                # an empty page ends the walk even if a cursor came back
                if page.next_cursor is None or not page.results:
                    break
                at = {
                    "cursor_sort": page.next_cursor.sort_value,
                    "cursor_acc": page.next_cursor.accession,
                }
                continue
            at = {"offset": at["offset"] + page.count}
            # a stale total otherwise pages forever
            if page.count == 0 or at["offset"] >= page.total:
                break
        return rows if limit is None else rows[:limit], total

    def _search_with_correction(
        self,
        params: SearchParamsType | str | None = None,
        **filters: Any,
    ) -> tuple[SearchCorrection | None, int | None, Iterator[SearchResult]]:
        """Return page-0 correction, total, and a lazy result iterator."""
        plan = _as_plan(params, filters)
        # page and count run together, so latency is max(page, count)
        with ThreadPoolExecutor(max_workers=2) as pool:
            page = pool.submit(self._fetch_search_page, plan.params)
            count = pool.submit(self._search_total, plan.params)
            first, total = page.result(), count.result()
        rows = self._iter_search_pages(plan.params, first=first)
        if plan.has_local_work:
            rows = iter(apply_plan(rows, plan))
        return first.correction, total if total is not None else first.total, rows

    def search(
        self,
        params: SearchParamsType | str | None = None,
        limit: int | None = None,
        *,
        single_cell: bool = False,
        microbes: str | None = None,
        **filters: Any,
    ) -> SearchResults:
        """
        Search projects and follow cursors past the first page.

        Pass `limit` to stop early. `expand=False` uses exact terms, and
        `exclude_ontology` removes named ontology sources from expansion.
        `case_sensitive=True` keeps only matches whose title or summary has the
        query words in the exact case, so "LINE" drops "cell line".

        `single_cell=True` keeps the studies flagged single-cell.
        `microbes="found"` keeps studies whose reads show a virus or a
        bacterium; `microbes="none"` keeps studies that were screened with no
        detection. Unscreened studies match neither. The microbe filter makes
        one request per result and reads the first `MICROBE_SCAN` results at most.
        """
        plan = _as_plan(params, filters)
        rows: Iterable[SearchResult] = self._iter_search_pages(plan.params)
        if plan.has_local_work:
            # A row dropped or reordered here has to move before limit counts.
            rows = apply_plan(rows, plan)
        rows = keep_studies(self, rows, single_cell=single_cell, microbes=microbes)
        if limit is not None:
            rows = itertools.islice(rows, limit)
        return SearchResults(list(rows))

    def search_nl(
        self,
        query: str,
        limit: int = 50,
        *,
        source: str | None = None,
        dry_run: bool = False,
    ) -> SearchResults:
        """
        Search projects with one English sentence.

        The server turns "human PBMC 10x from 2023" into a query and filters.
        What it cannot place comes back as a warning. A negation such as
        "excluding mouse" is stripped from matching and applied as no filter.
        `.parsed` on the result holds the reading
        (`q`, `filters`, `matched`, `excluded`, `warnings`). One page only:
        `limit` is 1 to 200. Set `dry_run=True` to inspect `.parsed` and not
        run the query. Use `search()` with those filters to walk further.
        """
        params: dict[str, Any] = {
            "q": query,
            "limit": min(max(1, int(limit)), COLLECTION_PAGE),
            "source": source,
            "dry_run": dry_run or None,
        }
        found = self._get(
            url=f"{self._base_url}/search/nl",
            params=params,
            response_model=SearchResponse,
        )
        parsed = found.parsed or {}
        emitted = [str(w) for w in (parsed.get("warnings") or [])]
        for warning in emitted:
            warnings.warn(warning, stacklevel=2)
        excluded = parsed.get("excluded") or []
        if excluded and not any("exclud" in w.lower() for w in emitted):
            warnings.warn(
                f"Exclusions detected ({excluded}) are not applied by the server; "
                "filter the returned rows locally.",
                stacklevel=2,
            )
        return found.to_results()

    def bulk_search(
        self,
        params: list[SearchParamsType],
        num_workers: int | None = None,
    ) -> dict[int, SearchResults]:
        """Run several searches in parallel, keyed by their index in params."""
        num_workers = _normalize_num_workers(num_workers)

        def _do_search(params: SearchParamsType) -> SearchResults:
            return self.search(params)

        with ThreadPoolExecutor(max_workers=num_workers) as pool:
            futures: dict[Future[SearchResults], int] = {
                pool.submit(_do_search, p): i for i, p in enumerate(params)
            }
            results: dict[int, SearchResults] = {}

            for f in as_completed(futures):
                idx = futures[f]
                results[idx] = f.result()

        return results

    def fetch_project_summary(self, accession_id: str) -> ProjectSummaryResult:
        """Fetch the short project record: title, organisms, dates, counts."""
        return self._get(
            url=f"{self._base_url}/project/{accession_id}/metadata",
            response_model=ProjectSummaryResult,
        )

    def bulk_fetch_project_summary(
        self, accession_ids: list[str]
    ) -> ProjectSummaryResultList:
        """Fetch short project records for many accessions in one request."""
        return self._poster(
            url=f"{self._base_url}/bulk/project-metadata",
            response_model=ProjectSummaryResultList,
            json={"accessions": accession_ids},
        )

    def fetch_project_metadata(self, accession_id: str) -> ProjectMetadataResult:
        """Fetch the full project record, including its supplementary files."""
        return self._get(
            url=f"{self._base_url}/project/{accession_id}",
            response_model=ProjectMetadataResult,
        )

    def fetch_supplementary_files(self, accession_id: str) -> SupplementaryFilesResult:
        """
        List a GEO/ArrayExpress/GEA project's supplementary files.

        Each file carries `gene_corruption`, its scan for Excel's
        gene-symbol-to-date autocorrupt bug. `None` means unscanned, not clean.
        """
        return self._get(
            url=f"{self._base_url}/project/{accession_id}/supplementary",
            response_model=SupplementaryFilesResult,
        )

    def fetch_samples(self, accession_id: str) -> ExperimentSampleList:
        """
        Fetch GEO or ArrayExpress sample records.

        Raises:
            ValueError: If the accession names another source.

        """
        if not accession_id.upper().startswith(_GEO_PREFIXES):
            msg = (
                "samples can be only fetched for GEO series and"
                " ArrayExpress experiments"
            )
            raise ValueError(msg)

        return self._get(
            url=f"{self._base_url}/geo/series/{accession_id}/samples",
            response_model=ExperimentSampleList,
        )

    def fetch_cross_references(self, accession_id: str) -> ProjectCrossReferenceList:
        """Fetch the accessions other archives record for the same data."""
        response = self._get(
            url=f"{self._base_url}/project/{accession_id}/xref",
            response_model=ProjectCrossReferenceResponse,
        )

        return response.xref

    def fetch_project_enriched_metadata(
        self, accession_id: str
    ) -> ProjectLLMEnrichedSampleMetadataResults:
        """Fetch prepared per-sample labels. Missing coverage returns empty."""
        response = self._get_or_none(
            f"{self._base_url}/project/{accession_id}/enriched",
            ProjectLLMEnrichedSampleMetadataResponse,
        )
        if response is None:
            return ProjectLLMEnrichedSampleMetadataResults([])
        return response.samples

    def fetch_study_experiments(self, study_id: str) -> StudyExperimentsResults:
        """Fetch the library preparations of a study."""
        return self._get(
            url=f"{self._base_url}/project/{study_id}/experiments",
            response_model=StudyExperimentsResults,
        )

    def fetch_study_runs(
        self, study_id: str, *, full: bool = False
    ) -> StudyRunsResults:
        """
        Fetch the sequencing runs of a study, with their file URLs.

        Args:
            study_id: A study accession, such as SRP310139 or PRJNA1458007.
            full: Read every run. The default is the backend's 500-run preview.
                Downloads require the full list.

        """
        response = self._get(
            url=f"{self._base_url}/project/{study_id}/runs",
            params={"full": True} if full else None,
            response_model=StudyRunsResponse,
        )

        return response.runs

    def classify_accession(self, accession_id: str) -> AccessionClassification:
        """Ask the API what an accession is and which source holds it."""
        return self._get(
            url=f"{self._base_url}/accession/{accession_id}/classify",
            response_model=AccessionClassification,
        )

    def fetch_run(self, run_id: str) -> StudyRunsResult:
        """Fetch one run, with its file URLs, sizes and checksums."""
        return self._get(
            url=f"{self._base_url}/run/{run_id}",
            response_model=StudyRunsResult,
        )

    def fetch_experiment_runs(self, experiment_id: str) -> StudyRunsResults:
        """List the runs of one experiment (SRX/ERX/DRX/CRX/HRX)."""
        response = self._get(
            url=f"{self._base_url}/experiment/{experiment_id}/runs",
            response_model=ExperimentRunsResponse,
        )
        return response.runs

    # Method names match SeqoutParquetClient for backend-neutral CLI paths.

    def _quiet(self, fn: Callable[[], T], /) -> T | None:
        """Run a lookup whose misses return None here."""
        try:
            return fn()
        except Exception:
            return None

    def resolve_study(self, accession: str) -> str | None:
        """
        Resolve a child accession to its study root.

        Exact routes: run via /run, GSA experiment via sample detail,
        SRA/DDBJ experiment via first run, and sample via sample detail. Search
        is the fallback.
        """
        if accession.upper().startswith(_STUDY_PREFIXES):
            return accession
        return self._study_by_lookup(accession) or self._study_by_search(accession)

    def _study_by_lookup(self, accession: str) -> str | None:
        """Ask the endpoint that knows, chosen by what the accession names."""
        up = accession.upper()
        if up.startswith(_RUN_PREFIXES):
            run = self._quiet(lambda: self.fetch_run(accession))
            return run.study_accession if run is not None else None
        if up.startswith(_EXP_PREFIXES):
            # GSA answers on sample-detail. SRA/DDBJ uses an experiment run.
            found = self._project_from_sample_detail(accession)
            if found:
                return found
            runs = self._quiet(lambda: self.fetch_experiment_runs(accession))
            return self.resolve_study(runs[0].run_accession) if runs else None
        if up.startswith(_SAMPLE_PREFIXES):
            return self._project_from_sample_detail(accession)
        return None

    def _study_by_search(self, accession: str) -> str | None:
        """Last resort. Works only when the accession is full-text indexed."""
        res = self._quiet(lambda: self.search(SearchParams(q=accession)))
        return next(
            (
                r.accession
                for r in res or []
                if r.accession.upper().startswith(_STUDY_PREFIXES)
            ),
            None,
        )

    def _project_from_sample_detail(self, accession: str) -> str | None:
        # GEO sample-detail is channel-shaped, unlike the other archives.
        fetch = (
            self.fetch_geo_sample_detailed_metadata
            if accession.upper().startswith("GSM")
            else self.fetch_sample_detailed_metadata
        )
        detail = self._quiet(lambda: fetch(accession))
        if detail is None or detail.project is None:
            return None
        return detail.project.accession or None

    def linked_study(self, accession: str) -> str | None:
        """Return a linked sequencing study, or fall back to GEA BioProject."""
        xref = self._quiet(lambda: self.fetch_cross_references(accession)) or []
        cands = [
            r.accession for r in xref if r.accession.upper().startswith(_STUDY_PREFIXES)
        ]
        for c in cands:  # prefer a real study accession over a BioProject
            if c.upper().startswith(("SRP", "ERP", "DRP")):
                return c
        if cands:
            return cands[0]
        meta = self._quiet(lambda: self.fetch_project_metadata(accession))
        return meta.bioproject if meta is not None else None

    def linked_geo(self, accession: str) -> str | None:
        """Return an SRA/ENA study's linked GEO series / ArrayExpress, via xref."""
        try:
            cands = [
                r.accession
                for r in self.fetch_cross_references(accession)
                if r.accession.upper().startswith(_GEO_PREFIXES)
            ]
        except Exception:
            return None
        return cands[0] if cands else None

    def gsm_series(self, gsm: str) -> str | None:
        """Return the GEO series (GSE) a GEO sample (GSM) belongs to."""
        try:
            detail = self.fetch_geo_sample_detailed_metadata(gsm)
        except Exception:
            return None
        return detail.project.accession if detail.project else None

    def search_author_projects(
        self, name: str, limit: int = 200
    ) -> AuthorProjectsResponse:
        """
        List every dataset an author is linked to through its publications.

        Args:
            name: The author name as it appears in the publication record.
            limit: Maximum datasets to return.

        """
        return self._get(
            url=f"{self._base_url}/author/projects",
            params={"q": name, "limit": limit},
            response_model=AuthorProjectsResponse,
        )

    def find_publication(
        self,
        ident: str | int | None = None,
        *,
        pmid: str | int | None = None,
        doi: str | None = None,
    ) -> PublicationLookupResult:
        """
        Look a publication up by PubMed ID or DOI and list the projects it names.

        Pass a bare PubMed ID (digits) or DOI (`10....`) positionally, or
        `pmid=` / `doi=` by keyword. A publication seqout does not hold comes
        back as an empty result.
        """
        pmid, doi = resolve_publication_id(ident, pmid=pmid, doi=doi)
        params = {"pmid": pmid} if pmid else {"doi": doi}
        res = self._get_or_none(
            f"{self._base_url}/publication", PublicationLookupResult, params
        )
        return PublicationLookupResult() if res is None else res

    def fetch_sample_metadata(self, sample_id: str) -> SampleMetadataResult:
        """Fetch one sample record."""
        return self._get(
            url=f"{self._base_url}/sample/{sample_id}",
            response_model=SampleMetadataResult,
        )

    def fetch_sample_detailed_metadata(self, sample_id: str) -> SampleDetailedMetadata:
        """Fetch one sample with every field the archive holds."""
        return self._get(
            url=f"{self._base_url}/sample-detail/{sample_id}",
            response_model=SampleDetailedMetadata,
        )

    def fetch_geo_sample_detailed_metadata(
        self, sample_id: str
    ) -> GeoSampleDetailedMetadata:
        """Fetch one GSM, including the supplementary files it carries."""
        return self._get(
            url=f"{self._base_url}/sample-detail/{sample_id}",
            response_model=GeoSampleDetailedMetadata,
        )

    def fetch_study(self, accession: str) -> Study:
        """
        Fetch one study: title, abstract, organisms, publication and counts.

        library_strategies, assay_l1, assay_l2 and num_experiments come back
        None. The REST API does not carry them, but connect("parquet") does.
        """
        meta = self.fetch_project_metadata(accession)

        design = meta.overall_design
        if isinstance(design, list):  # GEA sends a list of protocols
            design = "\n".join(design)
        published_at = None
        if meta.published_at:
            with contextlib.suppress(ValueError):
                published_at = datetime.date.fromisoformat(meta.published_at[:10])

        return Study(
            accession=meta.accession,
            title=meta.title,
            description=meta.summary,
            overall_design=design,
            pubmed_id=meta.pmid or (meta.pubmed_ids[0] if meta.pubmed_ids else None),
            journal=meta.journal,
            citation_count=meta.citation_count,
            aliases=meta.alias,
            organisms=list(meta.organisms or []),
            num_samples=len(meta.samples_ref),
            center_names=[meta.center_name] if meta.center_name else [],
            is_single_cell=bool(meta.is_single_cell),
            single_cell_modality=meta.single_cell_modality,
            published_at=published_at,
        )

    def _download_many(
        self,
        url_to_dest: dict[str, Path],
        num_workers: int | None,
        chunk_size: int,
        *,
        with_pbar: bool,
        md5s: dict[str, str] | None = None,
    ) -> None:
        def fetch(url: str, dest_path: Path) -> None:
            self._downloader(
                url=url,
                dest_path=dest_path,
                chunk_size=chunk_size,
                with_pbar=with_pbar,
            )

        download_all(
            url_to_dest, fetch, num_workers=num_workers, with_pbar=with_pbar, md5s=md5s
        )

    def sample_search(
        self,
        *,
        include_descendants: bool = True,
        sort: str = "sample",
        order: str = "asc",
        limit: int | None = None,
        single_cell: Literal["assay", "flag", "either"] | None = None,
        **filters: Any,
    ) -> Cohort:
        """
        Search harmonised samples across studies.

        Filters hit normalised tissue, disease, cell type, assay, age, and
        ontology IDs. At least one filter is required, because an unfiltered search
        returns every harmonised sample. `Cohort.total` counts matches
        before `limit`. `Cohort.filters` reports server-applied filters.

        `single_cell` decides how a sample counts as single-cell: `"assay"`
        reads assay text, `"flag"` reads `assay_is_single_cell`, `"either"`
        accepts both. `"flag"` and `single_cell_only` drop samples with a
        missing flag. `"assay"` and `"either"` filter locally, a page at a
        time, so `Cohort.total` still counts the server's matches.
        """
        filters = {k: v for k, v in filters.items() if v is not None}
        if single_cell is not None:
            if single_cell not in SINGLE_CELL_ROUTES:
                msg = f"single_cell must be one of {', '.join(SINGLE_CELL_ROUTES)}"
                raise ValueError(msg)
            if "single_cell_only" in filters:
                msg = (
                    "give single_cell or single_cell_only, not both: "
                    "single_cell_only is single_cell='flag'."
                )
                raise ValueError(msg)
        # flag filters server-side. Assay routes need unfiltered rows
        keep = None
        if single_cell == "flag":
            filters["single_cell_only"] = True
        elif single_cell is not None:
            keep = lambda s: is_single_cell(s, single_cell)  # noqa: E731
        if not filters:
            msg = (
                "give at least one filter: an unfiltered search would return "
                "every harmonised sample."
            )
            raise ValueError(msg)
        check_filters(filters)
        if sort not in SORTABLE:
            msg = f"sort must be one of {', '.join(SORTABLE)}"
            raise ValueError(msg)
        if order not in ("asc", "desc"):
            msg = "order must be 'asc' or 'desc'"
            raise ValueError(msg)
        if filters.get("single_cell_only") is True:
            logger.warning(
                "single_cell_only filters on assay_is_single_cell, which is "
                "missing for most samples; unscored samples are absent from the "
                "result. single_cell='assay' selects on the assay string, and "
                "'either' accepts both."
            )
        if limit is not None:
            limit = max(1, int(limit))

        rows: list[CohortSample] = []
        fetched = 0
        offset = 0
        page: CohortResponse | None = None
        while True:
            if limit is None:
                want = COHORT_PAGE
            elif keep is None:
                want = min(COHORT_PAGE, limit - len(rows))
            else:
                # oversample by the hit rate so far. The prior is one match in four
                need = (limit - len(rows)) * (fetched + 4) / (len(rows) + 1)
                want = min(COHORT_PAGE, math.ceil(need))
            page = self._get(
                url=f"{self._base_url}/samples/search",
                params={
                    **filters,
                    "include_descendants": include_descendants,
                    "sort": sort,
                    "order": order,
                    "limit": want,
                    "offset": offset,
                },
                response_model=CohortResponse,
            )
            fetched += len(page.samples)
            rows.extend(filter(keep, page.samples) if keep else page.samples)
            # A stale next_offset pages forever.
            if (
                not page.samples
                or page.next_offset is None
                or page.next_offset <= offset
            ):
                break
            if limit is not None and len(rows) >= limit:
                break
            offset = page.next_offset

        if limit is not None:
            rows = rows[:limit]  # the server or the page filter can overshoot
        return Cohort(
            rows,
            total=page.total if page else len(rows),
            filters=page.filters if page else {},
        )

    def fetch_single_cell(
        self,
        accession: str,
        limit: int | None = None,
        offset: int = 0,
        *,
        all_rows: bool = False,
    ) -> SingleCellSamples:
        """
        Per-sample matrix dimensions and read-derived calls for a study.

        `cells` counts matrix columns. Unfiltered 10x matrices count barcodes,
        so sums overcount. `flags` is None when unscreened and `[]` when
        screened with no gated hit. Set `all_rows=True` to include full
        microbial provenance (including background and low-breadth detections)
        on each sample's `detections` list. Missing Pentimento records return
        empty.
        """
        path = f"{self._base_url}/project/{accession.strip().upper()}/single-cell"

        def page(want: int, at: int) -> SingleCellResponse | None:
            params = {"limit": want, "offset": at, "all_rows": all_rows or None}
            return self._get_or_none(path, SingleCellResponse, params)

        want = PENTIMENTO_PAGE if limit is None else min(limit, PENTIMENTO_PAGE)
        first = page(want, offset)
        if first is None:
            return SingleCellSamples([])

        rows = list(first.samples)
        total = first.n_samples_detailed
        if total is not None:
            wanted = total - offset if limit is None else min(limit, total - offset)
            while len(rows) < wanted:
                more = page(
                    min(PENTIMENTO_PAGE, wanted - len(rows)), offset + len(rows)
                )
                # A stale total pages forever.
                if more is None or not more.samples:
                    break
                rows.extend(more.samples)

        return SingleCellSamples(
            rows,
            # longread_chemistry is None past the first page: only offset 0 computes it
            study=SingleCellStudy.model_validate(first.model_dump()),
            n_samples_total=total,
        )

    def fetch_microbes(
        self,
        accession: str,
        kind: Literal["all", "viral", "bacterial", "both"] = "all",
        *,
        min_breadth: float | None = None,
        min_kmer_mass: float | None = None,
        validated_only: bool = False,
        include_background: bool = False,
        limit: int = 500,
    ) -> Microbes:
        """
        Microbial sequence found in a sample's reads, by organism.

        Spike-in and negative controls stay out of totals. Reagent and skin
        organisms require `include_background`. Detections include gated and
        ungated organisms. Empty with `measurable` False means unscreened.
        """
        res = self._get(
            url=f"{self._base_url}/sample/{accession.strip().upper()}/microbes",
            params={
                "kind": kind,
                "min_breadth": min_breadth,
                "min_kmer_mass": min_kmer_mass,
                "validated_only": validated_only,
                "exclude_background": not include_background,
                "limit": limit,
            },
            response_model=MicrobesResponse,
        )
        if not res.measurable:
            logger.warning(
                "%s was never screened for microbes. The empty result reports "
                "missing data and rules nothing out; see Microbes.measurable.",
                accession,
            )
        return Microbes(
            res.by_organism,
            detections=res.detections,
            measurable=res.measurable,
            n_runs=res.n_runs,
            totals=res.totals,
            by_kingdom=res.by_kingdom,
            control_kingdoms=res.control_kingdoms,
        )

    def fetch_longread_summary(self) -> LongreadSummary:
        """Corpus-wide totals for studies with a PacBio or Oxford Nanopore run."""
        return self._get(
            url=f"{self._base_url}/longread/summary",
            response_model=LongreadSummary,
        )

    def fetch_longread_facets(self) -> dict[str, list[LongreadFacetValue]]:
        """
        Long-read facet study counts.

        Per technology, platform, instrument, organism, archive, chemistry and year.
        """
        return self._facets("/longread/facets")

    def fetch_longread_projects(
        self,
        *,
        technology: str | None = None,
        platform: str | None = None,
        instrument_model: str | None = None,
        library_strategy: str | None = None,
        organism: str | None = None,
        archive: str | None = None,
        chemistry: str | None = None,
        assay_l1: str | None = None,
        year: int | None = None,
        has_fastq: bool | None = None,
        has_sra: bool | None = None,
        long_read_only: bool | None = None,
        has_exact_chemistry: bool | None = None,
        is_single_cell: bool | None = None,
        q: str | None = None,
        sort: str = "n_experiments",
        order: str = "desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> LongreadProjects:
        """
        Studies with a PacBio or Oxford Nanopore experiment, any archive.

        A study mirrored in more than one archive counts once. `long_read_only`
        filters to studies with no other platform (None rows have no experiment
        rows to judge by). `is_single_cell` keeps only studies with (or
        without) the single-cell flag. The server has no such parameter, so
        this filters locally. `q` matches title or study_accession
        (case-insensitive substring).
        """
        params = {
            "technology": technology,
            "platform": platform,
            "instrument_model": instrument_model,
            "library_strategy": library_strategy,
            "organism": organism,
            "archive": archive,
            "chemistry": chemistry,
            "assay_l1": assay_l1,
            "year": year,
            "has_fastq": has_fastq,
            "has_sra": has_sra,
            "long_read_only": long_read_only,
            "has_exact_chemistry": has_exact_chemistry,
            "q": q,
            "sort": sort,
            "order": order,
        }
        keep = None
        if is_single_cell is not None:
            keep = lambda r: r.is_single_cell is is_single_cell  # noqa: E731
        rows, total = self._walk_pages(
            f"{self._base_url}/longread/projects",
            params,
            LongreadProjectsResponse,
            limit=limit,
            offset=offset,
            keep=keep,
        )
        return LongreadProjects(rows, total=total)

    def fetch_longread_chemistry(self, accession: str) -> list[LongreadRun]:
        """
        Every PacBio/Oxford Nanopore run for a study.

        Independent of single-cell status. `[]` means no long-read runs.
        """
        return self._get(
            url=f"{self._base_url}/project/{accession.strip().upper()}/longread-chemistry",
            response_model=LongreadChemistryResponse,
        ).runs

    def fetch_country_summary(self, code: str) -> CountrySummary:
        """
        Corpus-wide totals for studies submitted from one country.

        `code` can be an ISO-3166-1 alpha-2 code ("US", "IN"), an alpha-3 code
        ("USA", "IND"), or a country name ("India", "United States"). A code
        the server does not recognise raises `requests.HTTPError` with a 404.
        """
        iso2 = _normalize_country_alpha2(code)
        return self._get(
            url=f"{self._base_url}/country/{iso2}/summary",
            response_model=CountrySummary,
        )

    def fetch_country_facets(self, code: str) -> dict[str, list[CountryFacetValue]]:
        """Study counts per organism, assay, archive, year and single-cell status."""
        return self._facets(f"/country/{_normalize_country_alpha2(code)}/facets")

    def fetch_country_projects(
        self,
        code: str,
        *,
        organism: str | None = None,
        assay_l1: str | None = None,
        source: str | None = None,
        has_fastq: bool | None = None,
        has_sra: bool | None = None,
        is_single_cell: bool | None = None,
        q: str | None = None,
        sort: str = "year",
        order: str = "desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> CountryProjects:
        """
        Studies submitted from one country.

        `code` accepts an ISO-3166-1 alpha-2 code ("IN"), alpha-3 code ("IND"),
        or country name ("India"). Filter values come from
        `fetch_country_facets`. `q` matches title or study_accession
        (case-insensitive substring). `limit=None` (the default) walks every
        page. Pass a `limit` for a large country such as "US".
        """
        params = {
            "organism": organism,
            "assay_l1": assay_l1,
            "source": source,
            "has_fastq": has_fastq,
            "has_sra": has_sra,
            "is_single_cell": is_single_cell,
            "q": q,
            "sort": sort,
            "order": order,
        }
        rows, total = self._walk_pages(
            url=f"{self._base_url}/country/{_normalize_country_alpha2(code)}/projects",
            params=params,
            response_model=CountryProjectsResponse,
            limit=limit,
            offset=offset,
        )
        return CountryProjects(rows, total=total)

    def fetch_singlecell_summary(self) -> SingleCellSummary:
        """
        Corpus-wide totals for studies with single-cell evidence.

        Matrix or read-derived evidence, or a declared single-cell
        classification: the population `fetch_singlecell_projects` lists.
        `cells` excludes studies whose only matrix is unfiltered (raw 10x
        barcodes, not real cells).
        """
        return self._get(
            url=f"{self._base_url}/single-cell/summary",
            response_model=SingleCellSummary,
        )

    def fetch_singlecell_facets(self) -> dict[str, list[SingleCellFacetValue]]:
        """Study counts per chemistry, organism, tissue, modality and assay."""
        return self._facets("/single-cell/facets")

    def fetch_singlecell_projects(
        self,
        *,
        chemistry: str | None = None,
        organism: str | None = None,
        tissue: str | None = None,
        cell_or_nucleus: str | None = None,
        perturbation_method: str | None = None,
        intervention_kind: str | None = None,
        modality: str | None = None,
        assay_l1: str | None = None,
        year: int | None = None,
        has_matrix: bool | None = None,
        has_fastq: bool | None = None,
        has_sra: bool | None = None,
        is_long_read: bool | None = None,
        q: str | None = None,
        sort: str = "year",
        order: str = "desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> SingleCellProjects:
        """
        Studies with matrix or read-derived single-cell evidence, corpus-wide.

        Filter values come from `fetch_singlecell_facets`. `year` is the
        publication year. `q` matches title or study_accession
        (case-insensitive substring). `limit=None` (the default) walks every
        page.
        """
        params = {
            "chemistry": chemistry,
            "organism": organism,
            "tissue": tissue,
            "cell_or_nucleus": cell_or_nucleus,
            "perturbation_method": perturbation_method,
            "intervention_kind": intervention_kind,
            "modality": modality,
            "assay_l1": assay_l1,
            "year": year,
            "has_matrix": has_matrix,
            "has_fastq": has_fastq,
            "has_sra": has_sra,
            "is_long_read": is_long_read,
            "q": q,
            "sort": sort,
            "order": order,
        }
        rows, total = self._walk_pages(
            url=f"{self._base_url}/single-cell/projects",
            params=params,
            response_model=SingleCellProjectsResponse,
            limit=limit,
            offset=offset,
        )
        return SingleCellProjects(rows, total=total)

    def fetch_perturbation_summary(self) -> PerturbationSummary:
        """Corpus-wide totals for single-cell studies with perturbation evidence."""
        return self._get(
            url=f"{self._base_url}/perturbation/summary",
            response_model=PerturbationSummary,
        )

    def fetch_perturbation_facets(self) -> dict[str, list[PerturbationFacetValue]]:
        """
        Perturbation facet study counts.

        Per perturbation type, confidence, data availability, genetic
        subtype, perturbation method, compound, organism, tissue, readout
        assay, cell line, sample type and year.
        """
        return self._facets("/perturbation/facets")

    def fetch_perturbation_projects(
        self,
        *,
        perturbation_type: str | None = None,
        confidence: str | None = None,
        min_confidence: str | None = None,
        data_availability: str | None = None,
        genetic_subtype: str | None = None,
        perturbation_method: str | None = None,
        compound: str | None = None,
        readout_assay: str | None = None,
        cell_line: str | None = None,
        organism: str | None = None,
        tissue: str | None = None,
        year: int | None = None,
        has_matrix: bool | None = None,
        has_fastq: bool | None = None,
        has_control_arm: bool | None = None,
        is_pooled: bool | None = None,
        is_long_read: bool | None = None,
        q: str | None = None,
        sort: str = "confidence",
        order: str = "desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> PerturbationProjects:
        """
        Single-cell studies with genetic or chemical perturbation evidence.

        Detection is rule-based. `confidence` is `"high"`, `"medium"` or
        `"low"`. Use `min_confidence="medium"` for studies to rely on.
        `confidence` matches one tier exactly. Filter values come from
        `fetch_perturbation_facets`. `limit=None` (the default) walks every
        page.
        """
        params = {
            "perturbation_type": perturbation_type,
            "confidence": confidence,
            "min_confidence": min_confidence,
            "data_availability": data_availability,
            "genetic_subtype": genetic_subtype,
            "perturbation_method": perturbation_method,
            "compound": compound,
            "readout_assay": readout_assay,
            "cell_line": cell_line,
            "organism": organism,
            "tissue": tissue,
            "year": year,
            "has_matrix": has_matrix,
            "has_fastq": has_fastq,
            "has_control_arm": has_control_arm,
            "is_pooled": is_pooled,
            "is_long_read": is_long_read,
            "q": q,
            "sort": sort,
            "order": order,
        }
        rows, total = self._walk_pages(
            url=f"{self._base_url}/perturbation/projects",
            params=params,
            response_model=PerturbationProjectsResponse,
            limit=limit,
            offset=offset,
        )
        return PerturbationProjects(rows, total=total)

    def fetch_spatial_summary(self) -> SpatialSummary:
        """Corpus-wide totals for studies flagged spatial transcriptomics."""
        return self._get(
            url=f"{self._base_url}/spatial/summary",
            response_model=SpatialSummary,
        )

    def fetch_spatial_facets(self) -> dict[str, list[SpatialFacetValue]]:
        """
        Spatial transcriptomics facet study counts.

        Per platform, resolution, data availability, organism, tissue,
        readout assay, cell line, sample type and year.
        """
        return self._facets("/spatial/facets")

    def fetch_spatial_projects(
        self,
        *,
        platform: str | None = None,
        resolution: str | None = None,
        technology: str | None = None,
        data_availability: str | None = None,
        organism: str | None = None,
        tissue: str | None = None,
        readout_assay: str | None = None,
        cell_line: str | None = None,
        sample_type: str | None = None,
        year: int | None = None,
        has_matrix: bool | None = None,
        has_fastq: bool | None = None,
        is_long_read: bool | None = None,
        q: str | None = None,
        sort: str = "year",
        order: str = "desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> SpatialProjects:
        """
        Studies flagged single-cell modality "Spatial Transcriptomics".

        `platform` filters on a name from `fetch_spatial_facets` (Visium,
        Xenium, MERFISH, ...). A row's platform is often null, and a named one
        is a text mention, not proof the study ran it. `resolution` is
        "single-cell", "spot" or "roi" (GeoMx DSP). `technology` is "imaging",
        "sequencing" or "hybrid" (GeoMx DSP). It is a separate column from
        `resolution`, though the two match one-to-one today. `limit=None`
        (the default) walks every page.
        """
        params = {
            "platform": platform,
            "resolution": resolution,
            "technology": technology,
            "data_availability": data_availability,
            "organism": organism,
            "tissue": tissue,
            "readout_assay": readout_assay,
            "cell_line": cell_line,
            "sample_type": sample_type,
            "year": year,
            "has_matrix": has_matrix,
            "has_fastq": has_fastq,
            "is_long_read": is_long_read,
            "q": q,
            "sort": sort,
            "order": order,
        }
        rows, total = self._walk_pages(
            url=f"{self._base_url}/spatial/projects",
            params=params,
            response_model=SpatialProjectsResponse,
            limit=limit,
            offset=offset,
        )
        return SpatialProjects(rows, total=total)

    def fetch_disease_summary(
        self, collection: str
    ) -> DiseaseSummary | OntologyTermSummary:
        """
        Corpus-wide totals for a disease collection or a free-text MONDO term.

        `collection` is `"rare"` (NIH GARD, matched by exact MONDO xref) or
        `"nord"` (NORD, matched by name): both return `DiseaseSummary`. Any
        other string is resolved as free text against the full MONDO
        ontology and returns `OntologyTermSummary`. The model is picked from
        `collection` (`DISEASE_CURATED_COLLECTIONS`), never from the response.
        An unresolvable term raises `requests.HTTPError` with a 404.
        """
        seg, is_curated = _disease_segment(collection)
        model = DiseaseSummary if is_curated else OntologyTermSummary
        return self._get(
            url=f"{self._base_url}/disease/{seg}/summary",
            response_model=model,
        )

    def fetch_disease_facets(
        self, collection: str
    ) -> dict[str, list[DiseaseFacetValue]]:
        """
        Study counts per facet for a disease collection or free-text term.

        Both modes return the same `{value, studies}` facet shape.
        """
        return self._facets(f"/disease/{_disease_segment(collection)[0]}/facets")

    def fetch_disease_projects(
        self,
        collection: str,
        *,
        category: str | None = None,
        specialty: str | None = None,
        group: str | None = None,
        nord_type: str | None = None,
        ancestry: str | None = None,
        inheritance: str | None = None,
        disease: str | None = None,
        assay_category: str | None = None,
        organism: str | None = None,
        assay_l1: str | None = None,
        source: str | None = None,
        journal: str | None = None,
        country: str | None = None,
        is_single_cell: bool | None = None,
        is_long_read: bool | None = None,
        has_fastq: bool | None = None,
        has_sra: bool | None = None,
        q: str | None = None,
        scope: str = "human_primary",
        sort: str | None = None,
        order: str = "desc",
        limit: int | None = None,
        offset: int = 0,
    ) -> DiseaseProjects | DiseaseTermProjects:
        """
        Studies with a sample in a disease collection, or that match a MONDO term.

        `category`/`specialty`/`group`/`nord_type`/`ancestry`/`inheritance`/
        `disease`/`assay_category` apply only to a curated `collection`
        (`"rare"` or `"nord"`) and `assay_l1`/`source`/`journal`/`country`/
        `is_single_cell`/`is_long_read` only to a free-text term. One
        that does not apply to `collection` is rejected server-side with a 400
        that names what does apply. `scope` (`"human_primary"`,
        `"patient_derived_model"`, `"cell_line"`, `"all"`) applies only to a
        curated collection. `sort=None` (the default) uses the server's default
        for each mode ("cells" curated, "pub_date" term). `limit=None` walks
        every page.

        A curated collection pages by `offset`. A free-text term pages by
        keyset: each page's `next_cursor` becomes the next request's
        `cursor_sort`/`cursor_acc`, and a nonzero `offset` raises `ValueError`.
        """
        seg, is_curated = _disease_segment(collection)
        if not is_curated and offset:
            msg = (
                "offset does not apply to a free-text disease term, which pages "
                "by cursor; use limit to cap the rows."
            )
            raise ValueError(msg)
        params = {
            "category": category,
            "specialty": specialty,
            "group": group,
            "nord_type": nord_type,
            "ancestry": ancestry,
            "inheritance": inheritance,
            "disease": disease,
            "assay_category": assay_category,
            "organism": organism,
            "assay_l1": assay_l1,
            "source": source,
            "journal": journal,
            "country": country,
            "is_single_cell": is_single_cell,
            "is_long_read": is_long_read,
            "has_fastq": has_fastq,
            "has_sra": has_sra,
            "q": q,
            "scope": scope if is_curated else None,
            "sort": sort,
            "order": order,
        }
        rows, total = self._walk_pages(
            url=f"{self._base_url}/disease/{seg}/projects",
            params=params,
            response_model=DiseaseProjectsResponse
            if is_curated
            else DiseaseTermProjectsResponse,
            limit=limit,
            offset=offset,
            keyset=not is_curated,
        )
        result = DiseaseProjects if is_curated else DiseaseTermProjects
        return result(rows, total=total)

    def fetch_disease_aliases(self, q: str, limit: int = 20) -> DiseaseAliasResults:
        """Resolve a GARD or NORD disease name to its MONDO ids."""
        page = self._get(
            url=f"{self._base_url}/disease/aliases",
            params={"q": q, "limit": limit},
            response_model=DiseaseAliasResponse,
        )
        return DiseaseAliasResults(
            page.results, total=page.total, truncated=page.truncated
        )

    def fetch_tissue_summary(self, term: str) -> OntologyTermSummary:
        """
        Corpus-wide totals for a free-text UBERON tissue term.

        `term` is always resolved against UBERON. An unresolvable term raises
        `requests.HTTPError` with a 404.
        """
        return self._get(
            url=f"{self._base_url}/tissue/{_term_segment(term)}/summary",
            response_model=OntologyTermSummary,
        )

    def fetch_tissue_facets(self, term: str) -> dict[str, list[TissueFacetValue]]:
        """Study counts per organism, assay, source, journal, country and year."""
        return self._facets(f"/tissue/{_term_segment(term)}/facets")

    def fetch_tissue_projects(
        self,
        term: str,
        *,
        organism: str | None = None,
        assay_l1: str | None = None,
        source: str | None = None,
        journal: str | None = None,
        country: str | None = None,
        has_fastq: bool | None = None,
        has_sra: bool | None = None,
        is_single_cell: bool | None = None,
        is_long_read: bool | None = None,
        q: str | None = None,
        sort: str = "pub_date",
        order: str = "desc",
        limit: int | None = None,
    ) -> TissueProjects:
        """
        Studies with a sample in a tissue that matches `term`.

        Filter values come from `fetch_tissue_facets`. `q` matches title or
        study_accession (case-insensitive substring). `limit=None` walks
        every page.

        Pages by keyset: each page's `next_cursor` becomes the next request's
        `cursor_sort`/`cursor_acc`, as in `/search` `sortby` pagination. There
        is no `offset` parameter.
        """
        params = {
            "organism": organism,
            "assay_l1": assay_l1,
            "source": source,
            "journal": journal,
            "country": country,
            "has_fastq": has_fastq,
            "has_sra": has_sra,
            "is_single_cell": is_single_cell,
            "is_long_read": is_long_read,
            "q": q,
            "sort": sort,
            "order": order,
        }
        rows, total = self._walk_pages(
            url=f"{self._base_url}/tissue/{_term_segment(term)}/projects",
            params=params,
            response_model=TissueProjectsResponse,
            limit=limit,
            keyset=True,
        )
        return TissueProjects(rows, total=total)

    def _facets(self, path: str) -> dict[str, list[FacetValue]]:
        """GET a collection's `/facets`. Every collection shares one shape."""
        return self._get(url=f"{self._base_url}{path}", response_model=Facets).root

    def _get_or_none(
        self, url: str, response_model: type[T], params: dict | None = None
    ) -> T | None:
        """GET url, or None when the server answers 404."""
        try:
            return self._get(url=url, params=params, response_model=response_model)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == _NOT_FOUND:
                return None
            raise

    def fetch_search_suggest(self, query: str) -> SearchSuggestions:
        """Suggest spelling corrections for a query. Empty when it needs none."""
        q = SearchParams(q=query).q
        res = self._get(
            url=f"{self._base_url}/search/suggest",
            params={"q": q},
            response_model=SearchSuggestResponse,
        )
        return SearchSuggestions(res.suggestions)

    def fetch_search_facets(
        self,
        query: str,
        *,
        structured: bool = False,
        exclude_ontology: list[str] | None = None,
        **filters: Any,
    ) -> SearchFacetCounts:
        """
        Count a search's full match set by facet.

        Values order by `score`, the summed match rank, which is 0 without a
        query. Filters narrow the set counted: see `FACET_FILTERS`.

        Returns:
            One row per facet value, with `total` and `max_rank` attributes.

        """
        check_names(filters, self.FACET_FILTERS, "facet filter", "sq.FACET_FILTERS")
        checked = SearchParams(q=query, exclude_ontology=exclude_ontology)
        params: dict[str, Any] = {
            "q": checked.q,
            **filters,
            "structured": structured or None,
        }
        if checked.exclude_ontology:
            params["exclude_ontology"] = list(dict.fromkeys(checked.exclude_ontology))
        res = self._get(
            url=f"{self._base_url}/search/facets",
            params=params,
            response_model=SearchFacetsResponse,
        )
        rows = [
            SearchFacetValue.model_construct(facet=facet, **dict(b))
            for facet, buckets in res.facets.items()
            for b in buckets
        ]
        return SearchFacetCounts(rows, total=res.total, max_rank=res.max_rank)

    def _filter_values(self, path: str, **params: Any) -> FilterValues:
        res = self._get(
            url=f"{self._base_url}{path}",
            params=params or None,
            response_model=FilterValuesResponse,
        )
        return FilterValues(res.values, total=res.total)

    def fetch_library_strategies(self) -> FilterValues:
        """Values `library_strategy` accepts, with record counts."""
        return self._filter_values("/filters/library-strategies")

    def fetch_instrument_models(self) -> FilterValues:
        """Values `instrument_model` accepts, with record counts."""
        return self._filter_values("/filters/instrument-models")

    def fetch_journals(self, limit: int = 500) -> FilterValues:
        """Values `journal` accepts, most records first. `limit` is 1 to 5000."""
        return self._filter_values("/filters/journals", limit=_check_limit(limit))

    def fetch_centers(self, limit: int = 500) -> FilterValues:
        """List submitting centres, most records first. `limit` is 1 to 5000."""
        return self._filter_values("/filters/centers", limit=_check_limit(limit))

    def fetch_organisms(self, *, common_names: bool = False) -> Organisms:
        """Every organism across archives, optionally with its common name."""
        res = self._get(
            url=f"{self._base_url}/organisms",
            params={"common_names": common_names},
            response_model=OrganismsResponse,
        )
        rows = [
            o if isinstance(o, Organism) else Organism(scientific_name=o)
            for o in res.organisms
        ]
        return Organisms(rows, common_names=common_names)

    def fetch_assays(self, country: str | None = None) -> AssayValues:
        """
        Assay values at both levels, with study counts.

        `level` is `assay_l1` or `assay_l2`. `country` scopes the counts to
        one country, by name. None counts over every archive.
        """
        res = self._get(
            url=f"{self._base_url}/stats/global-contribution-filters",
            params={"country": country},
            response_model=AssayFiltersResponse,
        )
        return AssayValues(
            [
                AssayValue(level=level, value=v.value, count=v.count)
                for level, values in (
                    ("assay_l1", res.assay_l1),
                    ("assay_l2", res.assay_l2),
                )
                for v in values
            ]
        )

    def fetch_platforms(self) -> PlatformCounts:
        """Sequencing platforms, with record counts per archive."""
        res = self._get(
            url=f"{self._base_url}/platforms",
            response_model=PlatformsResponse,
        )
        return PlatformCounts(res.platforms)

    def fetch_single_cell_studies(
        self,
        min_evidence: int = 1,
        data: Literal["any", "matrix", "fastq", "both"] = "any",
        limit: int | None = None,
        offset: int = 0,
    ) -> SingleCellCorpusStudies:
        """
        Studies with single-cell evidence, one row each.

        `data` selects on `kind`: "matrix" keeps studies with a parsed counts
        matrix (filtered server-side), "fastq" those with linked reads, "both"
        those with both, "any" everything. Filters other than "matrix" run
        locally, so they read every page before `limit` counts. "any" warns
        when reads-only studies, which cannot feed a counts pipeline, came back.

        Args:
            min_evidence: Minimum independent measurements, 1 to 3.
            data: What the study must carry.
            limit: Maximum studies. None reads all, in pages of up to 1000.
            offset: Number of studies to skip, before local filtering.

        """
        if data not in _SINGLE_CELL_KINDS:
            msg = f"data must be one of {', '.join(_SINGLE_CELL_KINDS)}, not {data!r}."
            raise ValueError(msg)
        keep = _SINGLE_CELL_KINDS[data]
        require_matrix = data in ("matrix", "both")
        # local filters make limit count kept rows, so every page is read
        page_size = SINGLE_CELL_STUDIES_PAGE
        if limit is not None and keep is None:
            page_size = min(limit, SINGLE_CELL_STUDIES_PAGE)

        rows: list[SingleCellCorpusStudy] = []
        seen = 0
        while True:
            res = self._get_or_none(
                f"{self._base_url}/single-cell/studies",
                SingleCellStudiesResponse,
                {
                    "min_evidence": min_evidence,
                    "require_matrix": require_matrix,
                    "limit": page_size,
                    "offset": offset + seen,
                },
            )
            got = res.studies if res is not None else []
            if not got:
                break
            seen += len(got)
            rows.extend(r for r in got if keep is None or r.kind in keep)
            if limit is not None and len(rows) >= limit:
                break
            # no total comes back, so a short page is the last
            if len(got) < page_size:
                break
        if limit is not None:
            rows = rows[:limit]
        if data == "any":
            reads_only = sum(r.kind == "reads_only" for r in rows)
            if reads_only:
                logger.warning(
                    "%d of %d studies have no parsed counts matrix (reads_only). "
                    "data='matrix' keeps only what a matrix can be read from; "
                    "data='fastq' keeps what can be realigned.",
                    reads_only,
                    len(rows),
                )
        return SingleCellCorpusStudies(rows)

    def fetch_single_cell_status(self, accession: str) -> SingleCellStatusResult:
        """
        Whether a study is single-cell, and the evidence behind the call.

        `kind` is matrix_and_reads, matrix_reads_unscanned, matrix_only or
        reads_only. Empty when neither the unified catalogue nor the
        Pentimento knows the accession.
        """
        res = self._get_or_none(
            f"{self._base_url}/project/{accession.strip().upper()}/single-cell/status",
            SingleCellStatus,
        )
        return SingleCellStatusResult([] if res is None else [res])

    def fetch_single_cell_summary(self, accession: str) -> SingleCellStudySummaryResult:
        """Study-level single-cell rollup, empty when not in the Pentimento."""
        res = self._get_or_none(
            f"{self._base_url}/project/{accession.strip().upper()}/single-cell/summary",
            SingleCellStudySummary,
        )
        return SingleCellStudySummaryResult([] if res is None else [res])

    def fetch_similar(self, accession: str, limit: int = 10) -> SimilarStudies:
        """
        Find studies closest to `accession` in embedding space.

        Supports GEO series (`GSE*`) and SRA-family studies (`SRP*`, `ERP*`,
        `DRP*`). Returns an empty container when the study has no precomputed
        neighbours. `limit` is 1 to 100.
        """
        acc = accession.strip().upper()
        res = self._get_or_none(
            f"{self._base_url}/project/{acc}/similar",
            SimilarStudiesResponse,
            {"limit": _check_limit(limit, SIMILAR_LIMIT_MAX)},
        )
        return SimilarStudies([] if res is None else res.similar, accession=acc)

    def convert_accessions(
        self,
        accessions: str | Iterable[str],
        db: str | None = None,
    ) -> ConvertedAccessions:
        """
        Resolve and cross-reference accessions across archives in batches.

        Accepts a single accession or any iterable of accessions (GEO, SRA,
        ENA, DDBJ, ArrayExpress, GSA, BioProject, BioSample, or run IDs) and
        posts them to `/convert` in chunks of 200. Each row reports whether
        the accession is valid and indexed (`exists`), its parent `project`,
        linked accessions grouped by archive (`related`), PMID-inferred links
        (`inferred`), and `targets` when `db` is given.

        Args:
            accessions: One accession string or an iterable of accessions.
            db: Optional target archive (`"geo"`, `"sra"`, `"ena"`, `"dra"`,
                `"arrayexpress"`, `"gsa"`, `"gea"`, `"bioproject"`).

        """
        items = (
            [accessions]
            if isinstance(accessions, str)
            else [str(a) for a in accessions]
        )
        if not items:
            return ConvertedAccessions([])
        if db is not None:
            db = db.strip().lower()
            if db not in _CONVERT_DBS:
                msg = (
                    f"db must be one of {', '.join(sorted(_CONVERT_DBS))}, not {db!r}."
                )
                raise ValueError(msg)

        rows: list[ConvertedAccession] = []
        for i in range(0, len(items), CONVERT_BATCH):
            chunk = items[i : i + CONVERT_BATCH]
            payload: dict[str, Any] = {"accessions": chunk}
            if db is not None:
                payload["db"] = db
            res = self._poster(
                url=f"{self._base_url}/convert",
                json=payload,
                response_model=ConvertAccessionsResponse,
            )
            rows.extend(res.results)
        return ConvertedAccessions(rows)

    def fetch_tissue_microbes(
        self,
        *,
        cohort: Literal["human", "mouse", "all"] | None = None,
        tissue: str | None = None,
        organism: str | None = None,
        exclude_background: bool = False,
    ) -> TissueMicrobeRates:
        """
        Microbial detection rates per (cohort, tissue, organism) from Pentimento.

        Cells require at least 2 contributing studies and a tissue with at least
        200 screened samples (`quant_status = 'ok'`). Use `cohort="human"` or
        `"mouse"` for primary tissue samples (excluding cell lines, xenografts,
        organoids, reference RNA and TCR/BCR libraries), or `"all"` for every
        tissue-annotated sample.

        Args:
            cohort: Optional cohort filter (`"human"`, `"mouse"`, or `"all"`).
            tissue: Optional case-insensitive substring filter on tissue name.
            organism: Optional case-insensitive substring filter on microbe name.
            exclude_background: Drop reagent/skin background organisms.

        """
        if cohort is not None and cohort not in _MICROBE_COHORTS:
            msg = f"cohort must be one of 'human', 'mouse', 'all', not {cohort!r}."
            raise ValueError(msg)
        res = self._get(
            url=f"{self._base_url}/stats/tissue-microbes",
            response_model=TissueMicrobesResponse,
        )
        cells = res.cells
        tissues = res.tissues
        if cohort is not None:
            cells = [c for c in cells if c.cohort == cohort]
            tissues = [t for t in tissues if t.cohort == cohort]
        if tissue is not None:
            needle = tissue.strip().lower()
            cells = [c for c in cells if needle in (c.tissue or "").lower()]
            tissues = [t for t in tissues if needle in (t.tissue or "").lower()]
        if organism is not None:
            needle = organism.strip().lower()
            cells = [c for c in cells if needle in (c.organism or "").lower()]
        if exclude_background:
            cells = [c for c in cells if c.is_background is not True]
        return TissueMicrobeRates(
            cells,
            tissues=tissues,
            min_studies=res.min_studies,
            min_screened=res.min_screened,
        )

    def fetch_sample_values(
        self, column: str | None = None, limit: int = 50
    ) -> EnrichedColumns | FilterValues:
        """
        Discover harmonised sample columns and their top values for `sample_search()`.

        With `column=None`, lists all 17 harmonised sample columns with filled
        and distinct counts. With a column name (e.g. `"assay_category"`,
        `"tissue"`, `"sample_type"`), returns up to 100 top values and sample
        counts for that column.
        """
        if column is None:
            res = self._get(
                url=f"{self._base_url}/stats/enriched",
                response_model=EnrichedStatsResponse,
            )
            return EnrichedColumns(
                res.columns,
                enriched_projects=res.enriched_projects,
                enriched_samples=res.enriched_samples,
            )
        col = column.strip().lower()
        check_names([col], ENRICHED_COLUMNS, "sample column", "sq.list_sample_values()")
        res = self._get(
            url=f"{self._base_url}/stats/enriched/{col}",
            params={"limit": _check_limit(limit, ENRICHED_LIMIT_MAX)},
            response_model=EnrichedColumnValuesResponse,
        )
        return FilterValues(res.values, total=len(res.values))

    def fetch_last_updated(self, db: str | None = None) -> LastUpdated:
        """
        Latest indexed release timestamps per archive and backend version.

        Pass `db` (e.g. `"geo"`, `"sra"`, `"ena"`, `"arrayexpress"`, `"gsa"`,
        `"dra"`, `"gea"`) to query one archive, or omit it for all archives.
        """
        params = {"db": db.strip().lower()} if db is not None else None
        res = self._get(
            url=f"{self._base_url}/stats/last-updated",
            params=params,
            response_model=LastUpdatedResponse,
        )
        by_source = (
            dict(res.by_source)
            if res.by_source is not None
            else ({res.db: res.last_updated} if res.db else {})
        )
        rows = [
            LastUpdatedSource(source=src, last_updated=ts)
            for src, ts in by_source.items()
        ]
        return LastUpdated(
            rows,
            last_updated=res.last_updated,
            server_version=res.server_version,
        )

    def fetch_search_investigators(
        self,
        query: str,
        *,
        db: str | None = None,
        structured: bool = False,
        country: str | None = None,
        senior_only: bool = True,
        limit: int = 20,
        **filters: Any,
    ) -> SearchInvestigators:
        """
        Rank investigators (PIs or all authors) who publish studies on a topic.

        Args:
            query: Search text (supports the same boolean syntax as `search()`).
            db: Optional archive filter (`"geo"`, `"sra"`, etc.).
            structured: Parse `query` as an exact boolean query.
            country: Optional normalised country name filter.
            senior_only: Count senior (last) authors only. False counts all authors.
            limit: Maximum investigators returned, 1 to 200.
            **filters: Optional search filters (`organism`, `library_strategy`,
                `library_source`, `instrument_model`, `platform`, `journal`,
                `year_from`, `year_to`).

        """
        filters = {k: v for k, v in filters.items() if v is not None}
        check_names(
            filters,
            _INVESTIGATOR_FILTERS,
            "investigator filter",
            "help(sq.search_investigators)",
        )
        checked = SearchParams(q=query, db=db)
        params: dict[str, Any] = {
            "q": checked.q,
            "senior_only": senior_only,
            "limit": _check_limit(limit, INVESTIGATOR_LIMIT_MAX),
            **filters,
            "db": checked.db,
            "structured": structured or None,
            "country": country,
        }
        res = self._get(
            url=f"{self._base_url}/search/investigators",
            params=params,
            response_model=SearchInvestigatorsResponse,
        )
        return SearchInvestigators(
            res.investigators,
            total=res.total,
            matched_projects=res.matched_projects,
            scoped_projects=res.scoped_projects,
            covered_projects=res.covered_projects,
            senior_only=res.senior_only,
        )

    def tables(self) -> pd.DataFrame:
        """Raise because the table listing describes the Parquet dump."""
        _parquet_only("tables", "The REST API has no tables to list.")

    def resolve_bioproject(self, accession: str) -> str | None:
        """Resolve a BioProject (`PRJ*`) to its canonical project accession."""
        res = self._get_or_none(
            f"{self._base_url}/prj/{accession}",
            BioprojectResolution,
        )
        return res.project_accession if res is not None else None

    def fetch_bams(self, accession: str) -> BamFiles:
        """
        Return the alignment files a submitter sent for a study.

        Requester-pays BAMs are listed in `BamFiles.requester_pays` because
        anonymous clients cannot fetch them.
        """
        res = self._get_or_none(
            f"{self._base_url}/project/{accession}/bams",
            BamsResponse,
        )
        return BamFiles([]) if res is None else res.to_files()

    def download_bams(
        self,
        accession: str,
        out_dir: Path | str,
        *,
        num_workers: int | None = None,
        chunk_size: int = DEFAULT_DOWNLOAD_CHUNK_SIZE,
        with_pbar: bool = True,
    ) -> list[Path]:
        """
        Download openly readable submitted alignment files.

        Requester-pays files are reported but not fetched. Duplicate filenames
        are prefixed with run accession. Experiment and run accessions narrow
        the study list.
        """
        out_dir = Path(out_dir)
        bams = self.get(accession).bams
        if not bams.root:
            logger.warning("%s has no submitted alignment files", accession)
            return []

        paid = bams.requester_pays
        if paid:
            example = next((b.s3_url for b in paid if b.s3_url), None)
            logger.warning(
                "%d of %d alignment file(s) are in requester-pays storage and "
                "cannot be fetched anonymously.%s The full list, with sizes and "
                "checksums, is fetch_bams(%r).",
                len(paid),
                len(bams.root),
                f" Reading them bills your own account: "
                f"aws s3 cp --request-payer requester {example} ."
                if example
                else "",
                accession,
            )

        open_files = bams.openly_readable
        if not open_files:
            return []

        out_dir.mkdir(parents=True, exist_ok=True)
        names = _unique_bam_names(open_files)
        url_to_dest = {
            _normalize_url(b.open_url): out_dir / name
            for b, name in zip(open_files, names, strict=True)
        }
        self._download_many(
            url_to_dest,
            num_workers,
            chunk_size,
            with_pbar=with_pbar,
            md5s={_normalize_url(b.open_url): b.md5 for b in open_files if b.md5},
        )
        return list(url_to_dest.values())

    def fetch_citations(
        self,
        accession: str,
        type: Literal["original", "all"] = "original",  # noqa: A002
    ) -> str:
        """
        BibTeX for papers linked to a dataset.

        `type="all"` includes reanalysis papers. No linked paper returns an
        empty string.
        """
        try:
            return self._get(
                url=f"{self._base_url}/project/{accession}/cite",
                params={"type": type, "format": "bibtex"},
            )
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == _NOT_FOUND:
                return ""  # missing publications return an empty citation set
            raise

    def fetch_ontology_term(
        self,
        term: str,
        max_hops: int = 2,
        *,
        children: bool = True,
    ) -> OntologyTerm | None:
        """
        Look one term up in the ontology graph used for search expansion.

        Returns source identifiers, synonyms, and direct children. Missing terms
        return None. `max_hops` bounds synonyms. Children are direct.

        Args:
            term: The word or phrase to look up. Case does not matter.
            max_hops: How far to walk the synonym links, 1 to 4.
            children: Set False to skip the children, which is much cheaper.

        """
        return self._get_or_none(
            f"{self._base_url}/ontology/term",
            OntologyTerm,
            {"term": term, "max_hops": max_hops, "children": children},
        )

    def ontology_descendants(
        self, term: str, depth: int = 4, *, ontology: str | None = None
    ) -> list[str]:
        """
        List the identifiers of a term and of the terms below it.

        Walks the hierarchy down from `term` and makes one request for each
        term that has children.

        Args:
            term: The name of the term to start from.
            depth: How many levels to walk down.
            ontology: Keep the identifiers of one source, e.g. "CL". A child
                with no identifier from it is not followed.

        """
        ontology = check_ontology(ontology)
        top = self.fetch_ontology_term(term, 1)
        if top is None:
            return []
        ids, seen, kids = list(top.xrefs), {term}, top.children or []
        for level in range(depth):
            kids = [k for k in kids if k.name not in seen and ids_in(k.xrefs, ontology)]
            ids += [x for k in kids for x in k.xrefs]
            seen |= {k.name for k in kids}
            parents = dict.fromkeys(k.name for k in kids if k.has_children)
            if not parents or level == depth - 1:
                break
            below = (self.fetch_ontology_term(name, 1) for name in parents)
            kids = [k for t in below if t is not None for k in t.children or []]
        return list(dict.fromkeys(ids_in(ids, ontology)))

    def search_ontology(
        self, query: str, *, ontology: str | None = None, limit: int = 20
    ) -> list[OntologyHit]:
        """
        Find ontology terms whose names resemble a query, typos allowed.

        Every word of the query has to be in the name, give or take a letter
        or two. Best match first.

        Args:
            query: The name to look for.
            ontology: Keep only terms with an identifier from this source,
                e.g. "CL" for cell types. Default keeps all sources.
            limit: The most terms to return, 1 to 100.

        """
        ontology = check_ontology(ontology)
        params: dict[str, Any] = {"q": query[:MAX_LENGTH], "limit": limit}
        if ontology:
            # an older server ignores the filter, so the client applies it here also
            params["ontology"] = ontology
        found = self._get(
            url=f"{self._base_url}/ontology/search",
            response_model=OntologySearchResult,
            params=params,
        )
        return [t for t in found.terms if ids_in(t.xrefs, ontology)]

    def match_ontology(
        self,
        labels: Iterable[object],
        *,
        ontology: str | None = None,
        min_score: float = 0.7,
        num_workers: int | None = None,
    ) -> pd.DataFrame:
        """
        Match free-text labels to ontology terms, abbreviations and all.

        A label is tried as typed, then rewritten towards the ontology's
        wording ("CD14 Mono" to "cd14 monocyte"), then searched for by name.
        The first step that finds a term in `ontology` wins. Labels that are
        not cell types ("Doublet", "Unknown") stay unmatched.

        Args:
            labels: The labels. Repeats and missing values are dropped.
            ontology: The source to match in, e.g. "CL". Default takes a term
                from any source, which lets a gene symbol claim a label.
            min_score: Least word overlap, 0 to 1, for a name-search match.
            num_workers: Threads for the lookups. The API allows 100 requests
                a minute, so more than a few only wait.

        Returns:
            One row per distinct label: `label`, `query` (the rewritten
            label), `id`, `name` (the term as the graph spells it), `match`
            and `score`. `match` is "exact", "normalised", "fuzzy" (found by
            name search), "partial" (found once words the ontology has no
            term for, such as marker genes, were set aside) or missing.

        """
        ontology = check_ontology(ontology)
        distinct = list(
            dict.fromkeys(
                str(v).strip() for v in labels if not pd.isna(v) and str(v).strip()
            )
        )

        # "B cells" and "12_B cells" normalise alike and share their lookups
        @functools.cache
        def term(text: str) -> OntologyTerm | None:
            return self.fetch_ontology_term(text, 1, children=False)

        @functools.cache
        def search(text: str) -> list[dict[str, Any]]:
            hits = self.search_ontology(text, ontology=ontology, limit=100)
            return [h.model_dump() for h in hits]

        def one(label: str) -> dict[str, Any]:
            return _match_label(label, ontology, min_score, term, search)

        with ThreadPoolExecutor(max_workers=num_workers or 4) as pool:
            rows = list(pool.map(one, distinct))
        return pd.DataFrame(
            rows, columns=["label", "query", "id", "name", "match", "score"]
        )

    def map_to_ontology(
        self,
        df: pd.DataFrame,
        columns: str | Iterable[str],
        *,
        ontology: str | None = None,
        use_synonyms: bool = False,
        max_hops: int = 1,
        min_score: float = 0.7,
        num_workers: int | None = None,
        fuzzy: bool = False,
    ) -> pd.DataFrame:
        """
        Add ontology identifier columns for free-text labels.

        Each named column gets `<column>_ontology_id` with comma-joined CURIEs.
        Unknown labels and empty cells become NA. `use_synonyms=True` borrows
        identifiers only when the label has none, which can change specificity.

        `fuzzy=True` matches with `match_ontology()` instead of an exact
        lookup, so "CD14 Mono" finds its term, and adds
        `<column>_ontology_name` and `<column>_ontology_match` ("exact",
        "normalised", "fuzzy", "partial") beside the identifier. Read the rows
        that are not "exact": the nearest name is not always the right cell.
        It cannot be combined with `use_synonyms`.

        Args:
            df: The frame to copy and annotate.
            columns: One column name, or several.
            ontology: Keep only identifiers from this source, e.g. "CL" or
                "UBERON". Default keeps all sources.
            use_synonyms: Let labels with no identifiers borrow from synonyms.
            max_hops: How far to walk synonym links, 1 to 4.
            min_score: Least word overlap, 0 to 1, for fuzzy name-search matches.
            num_workers: Threads for the lookups. One request per distinct label.
            fuzzy: Match with `match_ontology()` and add the term's name.

        """
        names = [columns] if isinstance(columns, str) else list(columns)
        missing = [c for c in names if c not in df.columns]
        if missing:
            msg = f"{', '.join(missing)} not in the frame"
            raise KeyError(msg)
        ontology = check_ontology(ontology)

        if fuzzy:
            if use_synonyms:
                msg = "use_synonyms is not read when fuzzy=True"
                raise ValueError(msg)
            values = [v for c in names for v in df[c].dropna()]
            hits = self.match_ontology(
                values,
                ontology=ontology,
                min_score=min_score,
                num_workers=num_workers,
            ).set_index("label")
            out = df.copy()
            for c in names:
                key = (
                    df[c]
                    .astype("object")
                    .map(lambda v: v if pd.isna(v) else str(v).strip())
                )
                out[f"{c}_ontology_id"] = key.map(hits["id"])
                out[f"{c}_ontology_name"] = key.map(hits["name"])
                out[f"{c}_ontology_match"] = key.map(hits["match"])
            return out

        labels = sorted(
            {
                text.strip()
                for c in names
                for text in df[c].dropna().astype(str)
                if text.strip()
            }
        )
        with ThreadPoolExecutor(max_workers=_normalize_num_workers(num_workers)) as p:
            found = dict(
                zip(
                    labels,
                    p.map(
                        lambda t: self.fetch_ontology_term(t, max_hops, children=False),
                        labels,
                    ),
                    strict=True,
                )
            )
        ids = {
            k: _ontology_ids(v, ontology, use_synonyms=use_synonyms)
            for k, v in found.items()
        }

        out = df.copy()
        for c in names:
            out[f"{c}_ontology_id"] = (
                df[c]
                .astype("object")
                .map(lambda v: None if pd.isna(v) else ids.get(str(v).strip()))
            )
        return out

    def download_project_supplementary_data(
        self,
        metadata: ProjectMetadataResult,
        out_dir: Path | str,
        *,
        num_workers: int | None = None,
        chunk_size: int = DEFAULT_DOWNLOAD_CHUNK_SIZE,
        with_pbar: bool = True,
    ) -> None:
        """
        Download a project's supplementary files into out_dir.

        Args:
            metadata: The project record, from fetch_project_metadata.
            out_dir: Created if it does not exist.
            num_workers: Parallel downloads. Defaults to the core count less two,
                at most 8: the archives throttle on connection count.
            chunk_size: Bytes per read from the socket.
            with_pbar: Show overall download progress. False suppresses it.

        """
        self.download_files(
            [url for url, _ in metadata.supplementary_data],
            Path(out_dir),
            num_workers=num_workers,
            chunk_size=chunk_size,
            with_pbar=with_pbar,
        )

    def download_files(
        self,
        urls: list[str],
        out_dir: Path | str,
        *,
        names: list[str] | None = None,
        md5s: list[str | None] | None = None,
        num_workers: int | None = None,
        chunk_size: int = DEFAULT_DOWNLOAD_CHUNK_SIZE,
        with_pbar: bool = True,
    ) -> None:
        """
        Download a bare list of URLs into out_dir, as `names` when given.

        A file whose checksum is not the one in `md5s` is deleted and raises.
        """
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        url_to_dest = _url_destinations(urls, out_dir, names)
        self._download_many(
            url_to_dest,
            num_workers,
            chunk_size,
            with_pbar=with_pbar,
            # keyed by URL: two spellings of one URL are one download
            md5s=_md5_by_url(urls, md5s),
        )

    def download_study_runs_data(
        self,
        runs: StudyRunsResults,
        out_dir: Path | str,
        mode: StudyRunDownloadMode | None = None,
        *,
        num_workers: int | None = None,
        chunk_size: int = DEFAULT_DOWNLOAD_CHUNK_SIZE,
        with_pbar: bool = True,
    ) -> None:
        """
        Download the read files of every run into out_dir.

        Takes the same copy per run as the R client's `download_runs()`, and the
        same files `runs.files(mode)` lists. Runs not served in `mode` are
        skipped with a warning.

        Args:
            runs: The runs to fetch, from fetch_study_runs or Dataset.runs. Pass a
                filtered list to fetch a subset.
            out_dir: Created if it does not exist.
            mode: Which copy to take: "fastq", "sra" (NCBI's full-quality copy)
                or "sra_lite" (binned quality scores). None takes the first each
                run offers, in that order.
            num_workers: Parallel downloads. Defaults to the core count less two,
                at most 8: the archives throttle on connection count.
            chunk_size: Bytes per read from the socket.
            with_pbar: Show overall download progress. False suppresses it.

        Raises:
            ValueError: If no run is served in `mode`, or `mode` is not one.

        """
        files = _run_files_to_fetch(runs, mode)
        self.download_files(
            [f.url for f in files],
            Path(out_dir),
            names=[f.name for f in files],
            md5s=[f.md5 for f in files],
            num_workers=num_workers,
            chunk_size=chunk_size,
            with_pbar=with_pbar,
        )

    def close(self) -> None:
        """Release client resources. The HTTP session is process-wide and stays open."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()
