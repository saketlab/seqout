from __future__ import annotations

import json
from collections import Counter
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

from seqout.models.models import BaseContainer
from seqout.ontology_match import check_ontology

_MAX_QUERY_LENGTH = 500


def _join_authors(v: Any) -> Any:
    """
    Accept an author list as well as the joined string GEO and SRA send.

    GSA (CRA/HRA) returns authors as a list on the project endpoint.
    """
    if isinstance(v, list):
        return ", ".join(str(a) for a in v if a) or None
    return v


class SearchParams(BaseModel):
    """
    Parameters accepted by the full-text ``/search`` endpoint.

    ``extra="forbid"`` keeps undeclared filters from becoming unfiltered searches.
    """

    model_config = ConfigDict(extra="forbid")

    q: str | None = None  # optional when at least one filter is set (query-less)
    db: Literal["geo", "sra", "arrayexpress", "ena", "gsa", "dra", "gea"] | None = None
    organism: str | None = None
    library_strategy: list[str] | None = None  # GEO/SRA only, NULL elsewhere
    library_source: list[str] | None = None  # SRA only, NULL elsewhere
    platform: list[str] | None = None  # GEO/SRA only, NULL elsewhere
    country: list[str] | None = None
    journal: list[str] | None = None
    instrument_model: list[str] | None = None
    multi_platform: bool | None = None
    # studies with a PacBio or Oxford Nanopore experiment, any archive
    long_read: bool | None = None
    sortby: Literal["citations", "journal", "year"] | None = None
    order: Literal["asc", "desc"] | None = "desc"
    date_from: str | None = None  # ISO yyyy-mm-dd. Server filters on updated_at.
    date_to: str | None = None
    # exact-term search flag for boolean syntax and expansion-off queries
    structured: bool | None = None
    # ontology sources omitted from term expansion
    exclude_ontology: list[str] | None = None
    # keep matches whose title or summary has the query words in the exact case
    case_sensitive: bool | None = None
    offset: int | None = None
    cursor_rank: float | None = None
    cursor_acc: str | None = None
    cursor_sort: str | None = None

    @field_validator(
        "library_strategy",
        "library_source",
        "platform",
        "country",
        "journal",
        "instrument_model",
        "exclude_ontology",
        mode="before",
    )
    @classmethod
    def _wrap_scalar(cls, v: Any) -> Any:
        return [v] if isinstance(v, str) else v

    @field_validator("exclude_ontology")
    @classmethod
    def _ontologies_must_be_known(cls, v: list[str] | None) -> list[str] | None:
        """Match the id whatever the caller capitalised: MeSH is easy to lose."""
        if v is None:
            return None
        # an empty name names no ontology
        return [o for o in (check_ontology(str(o).strip()) for o in v) if o]

    @field_validator("q")
    @classmethod
    def _query_must_be_valid(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()

        if not v:
            msg = "search query cannot be empty"
            raise ValueError(msg)
        if len(v) > _MAX_QUERY_LENGTH:
            msg = "query cannot exceed 500 characters"
            raise ValueError(msg)

        return v


class StructuredSearchParams(BaseModel):
    """
    Parameters accepted by the ``/search/structured`` endpoint.

    Unsupported full-text fields are forbidden here because FastAPI drops
    undeclared query parameters silently.
    """

    model_config = ConfigDict(extra="forbid")

    q: str | None = None
    organism: str | None = None
    library_strategy: str | None = None
    platform: str | None = None
    country: str | None = None
    source: str | None = None
    journal: str | None = None
    instrument_model: str | None = None
    multi_platform: bool | None = None
    assay_l1: str | None = None
    assay_l2: str | None = None
    geo_country: str | None = None
    geo_country_code: str | None = None
    geo_country_code_iso2: str | None = None
    geo_city: str | None = None
    geo_state: str | None = None
    geo_district: str | None = None
    geo_postcode: str | None = None
    geo_lat: float | None = None
    geo_lng: float | None = None
    geo_radius_km: float | None = None
    # day-granularity bounds. published_* is study release date.
    # pub_date_* is linked paper date. Full day-level dates only.
    published_after: str | None = None
    published_before: str | None = None
    pub_date_after: str | None = None
    pub_date_before: str | None = None
    # narrow to studies with a matching sample, on harmonised fields
    sample_tissue: str | None = None
    sample_disease: str | None = None
    sample_cell_type: str | None = None
    cursor_rank: float | None = None
    cursor_acc: str | None = None
    cursor_sort: str | None = None

    @field_validator(
        "library_strategy",
        "platform",
        "country",
        "journal",
        "instrument_model",
        mode="before",
    )
    @classmethod
    def _unwrap_single(cls, v: Any) -> Any:
        if isinstance(v, list):
            if not v:
                return None
            if len(v) == 1:
                return v[0]
            msg = "structured search accepts a single value per filter"
            raise ValueError(msg)
        return v


class Publication(BaseModel):
    doi: str | None = None
    issn: str | None = None
    pmid: str | None = None
    title: str | None = None
    authors: str | None = None
    journal: str | None = None
    pub_date: str | None = None
    citation_count: int | None = None
    journal_h_index: int | None = None
    journal_i10_index: int | None = None
    journal_works_count: int | None = None
    journal_cited_by_count: int | None = None
    journal_2yr_mean_citedness: float | None = None

    @field_validator("pub_date", mode="before")
    @classmethod
    def _pub_date_to_str(cls, v: object) -> str | None:
        return str(v) if v is not None else None  # API sends a bare int year sometimes

    @field_validator("authors", mode="before")
    @classmethod
    def _normalize_authors(cls, v: Any) -> Any:
        return _join_authors(v)


class LinkedProject(BaseModel):
    accession: str
    source: str | None = None
    title: str | None = None
    via: str | None = None  # the table the publication link came from


class LinkedProjects(BaseContainer[LinkedProject]):
    pass


class InstituteFacet(BaseModel):
    name: str
    count: int = 0


class PublicationLookupResult(BaseModel):
    """Reverse lookup: the projects linked to a publication (pmid/doi)."""

    pmid: str | None = None
    doi: str | None = None
    title: str | None = None
    journal: str | None = None
    projects: LinkedProjects = Field(default_factory=lambda: LinkedProjects([]))
    total_projects: int = 0

    @field_validator("pmid", mode="before")
    @classmethod
    def _pmid_to_str(cls, v: object) -> str | None:
        return str(v) if v is not None else None


class SearchResult(BaseModel):
    accession: str
    alias: list[str] = []
    title: str
    summary: str | None = None
    published_at: str | None = None
    updated_at: str | None = None
    organisms: list[str] = []
    countries: list[str] = []
    library_strategies: list[str] = []
    rank: float | None = None  # NULL on query-less (filter-only) search: no FTS score
    source: str | None = None  # absent on /author/projects rows (derive from prefix)
    total_count: int | None = None
    instrument_models: list[str] = []
    publications: list[Publication] = []
    pmid: str | None = None
    publication_title: str | None = None
    journal: str | None = None
    doi: str | None = None
    authors: str | None = None
    citation_count: int = 0
    center_name: str | None = None
    country_code: str | None = None
    is_single_cell: bool | None = None
    single_cell_modality: str | None = None

    @field_validator(
        "alias",
        "organisms",
        "countries",
        "library_strategies",
        "instrument_models",
        "publications",
        mode="before",
    )
    @classmethod
    def _null_to_empty_list(cls, v: Any) -> list:
        if not v:
            return []
        if isinstance(v, str):
            return [v]
        return v

    @field_validator("citation_count", mode="before")
    @classmethod
    def _normalize_nullable_ints(cls, v: Any) -> int:
        return v or 0

    @field_validator("countries", mode="after")
    @classmethod
    def _lowercase_list(cls, v: list[str]) -> list[str]:
        return [item.lower() for item in v]

    @model_validator(mode="after")
    def _normalize_countries(self) -> SearchResult:
        if self.countries:
            self.country_code = self.countries[0].upper()

        self.countries = [code.upper() for code in self.countries]
        return self

    @field_validator("authors", mode="before")
    @classmethod
    def _normalize_authors(cls, v: Any) -> Any:
        return _join_authors(v)

    def has_organism(self, org: str) -> bool:
        return any(o.casefold() == org.casefold() for o in self.organisms)


class NextCursor(BaseModel):
    rank: float | None = None  # rank-based paging, absent for a sorted search
    accession: str
    sort_value: float | None = None  # present for a sorted search


class SearchCorrection(BaseModel):
    """
    Spelling correction the backend applied to a text query.

    replaced: results use the corrected query.
    augmented: original results plus typo-corrected extras.
    """

    original_query: str
    corrected_query: str
    mode: Literal["replaced", "augmented"]
    original_total: int | None = None
    extra_results: list[SearchResult] = []

    @field_validator("extra_results", mode="before")
    @classmethod
    def _null_to_empty_list(cls, v: Any) -> list:
        return v or []


class SearchResponse(BaseModel):
    # /search/nl with dry_run sends only `parsed`
    results: list[SearchResult] = []
    total: int | None = None  # null when the backend skips the count on broad queries
    took_ms: float | None = None
    next_cursor: NextCursor | None = None
    correction: SearchCorrection | None = None
    # /search/nl only: how the server read the sentence
    parsed: dict[str, Any] | None = None

    def to_results(self) -> SearchResults:
        out = SearchResults(self.results)
        out._parsed = self.parsed  # noqa: SLF001 - the container is this module's
        return out


class SupplementaryFile(BaseModel):
    """
    Processed file uploaded by a submitter, plus carrying record.

    `sample` is None for series-level files. `type` is the archive label.
    """

    sample: str | None = None
    file: str | None = None
    type: str | None = None
    url: str

    @classmethod
    def from_record(cls, raw: Any, sample: str | None) -> SupplementaryFile | None:
        """
        Read one archive supplementary entry.

        GEO writes literal "NONE". Entries without a URL scheme are dropped.
        """
        url, kind = (raw, None) if isinstance(raw, str) else (None, None)
        if isinstance(raw, (list, tuple)) and raw:
            url, kind = raw[0], (raw[1] if len(raw) > 1 else None)
        elif isinstance(raw, dict):
            url = raw.get("#text") or raw.get("url")
            kind = raw.get("@type") or raw.get("type")
        if not isinstance(url, str) or "://" not in url:
            return None
        return cls(sample=sample, file=url.rsplit("/", 1)[-1], type=kind, url=url)


class SupplementaryFiles(BaseContainer[SupplementaryFile]):
    """Every processed file of a dataset, the series' own and its samples'."""

    @property
    def series(self) -> list[SupplementaryFile]:
        """The files the series carries itself."""
        return [f for f in self.root if f.sample is None]

    @property
    def per_sample(self) -> list[SupplementaryFile]:
        """The files that belong to one sample."""
        return [f for f in self.root if f.sample is not None]


class BamFile(BaseModel):
    """
    One submitted alignment file and where it can be read.

    `url`/`https_url` are anonymous. `s3_url` is requester-pays and bills the
    caller, so callers see it without a fetch.
    """

    run_accession: str | None = None
    experiment_accession: str | None = None
    filename: str | None = None
    semantic_name: str | None = None
    size: int | None = None
    md5: str | None = None
    url: str | None = None
    https_url: str | None = None
    s3_url: str | None = None

    @property
    def open_url(self) -> str | None:
        """The URL any client can read, or None when it is requester-pays."""
        return self.url or self.https_url or None

    @field_validator("size", mode="before")
    @classmethod
    def _size_to_int(cls, v: Any) -> int | None:
        return int(v) if v not in (None, "") else None

    @field_validator("url", "https_url", "s3_url", mode="before")
    @classmethod
    def _blank_to_none(cls, v: Any) -> Any:
        return v or None


class BamFiles(BaseContainer[BamFile]):
    """A study's alignment files with computed totals."""

    @property
    def total_bams(self) -> int:
        return len(self.root)

    @property
    def total_bam_bytes(self) -> int:
        return sum(b.size or 0 for b in self.root)

    @property
    def openly_readable(self) -> list[BamFile]:
        """The files this client can fetch without an account."""
        return [b for b in self.root if b.open_url]

    @property
    def requester_pays(self) -> list[BamFile]:
        """The files only a paying account can read."""
        return [b for b in self.root if not b.open_url]


class BamsResponse(BaseModel):
    """The /project/{acc}/bams envelope."""

    model_config = ConfigDict(extra="ignore")

    total_bams: int = 0
    total_bam_bytes: int = 0
    bams: list[BamFile] = []

    def to_files(self) -> BamFiles:
        return BamFiles(self.bams)


class SearchTotal(BaseModel):
    """The count from /search/facets. The facet buckets are ignored."""

    model_config = ConfigDict(extra="ignore")

    total: int | None = None


class SearchResults(BaseContainer[SearchResult]):
    """Search hits with subsetting and summary helpers."""

    _parsed: dict[str, Any] | None = PrivateAttr(default=None)

    @property
    def parsed(self) -> dict[str, Any] | None:
        """How the server read the sentence. Set by `search_nl()` only."""
        return self._parsed

    def offset(self, n: int) -> SearchResults:
        """Drop the first n hits."""
        return SearchResults(self.root[n:])

    def limit(self, n: int) -> SearchResults:
        """Keep the first n hits."""
        return SearchResults(self.root[:n])

    def slice(self, start: int, stop: int) -> SearchResults:
        """Keep hits from start up to stop."""
        return SearchResults(self.root[start:stop])

    def filter(self, **kwargs: Any) -> SearchResults:
        """
        Keep hits whose fields all equal the given values.

        String comparisons ignore case. A missing field drops the hit.

        Args:
            **kwargs: Field name to required value, e.g. source="geo".

        """
        filtered = self.root

        for field, value in kwargs.items():
            is_string_filter = isinstance(value, str)
            filtered = [
                r
                for r in filtered
                if (field_val := getattr(r, field, None)) is not None
                and (
                    field_val.casefold() == value.casefold()
                    if is_string_filter and isinstance(field_val, str)
                    else field_val == value
                )
            ]

        return SearchResults(filtered)

    def exclude(self, **kwargs: Any) -> SearchResults:
        """
        Drop hits whose fields equal the given values.

        Comparison is exact and case-sensitive.

        Args:
            **kwargs: Field name to unwanted value.

        """
        filtered = self.root
        for field, value in kwargs.items():
            filtered = [r for r in filtered if getattr(r, field, None) != value]
        return SearchResults(filtered)

    def by_source(self, source: str) -> SearchResults:
        """Keep hits from one archive, e.g. geo or sra."""
        return self.filter(source=source)

    def by_organism(self, organism: str) -> SearchResults:
        """Keep hits that list the given organism."""
        return SearchResults([r for r in self if r.has_organism(organism)])

    def organisms(self) -> Counter[str]:
        """Count how often each organism appears across the hits."""
        return Counter(org for r in self.root for org in r.organisms)

    def sources(self) -> Counter[str]:
        """Count the hits from each archive."""
        return Counter(r.source for r in self.root if r.source)

    def countries(self) -> Counter[str]:
        """Count the hits from each submitting country."""
        return Counter(c for r in self.root for c in r.countries)

    def sort_by(self, field: str, *, reverse: bool = False) -> SearchResults:
        """
        Order the hits by one field.

        Hits with None sort last in either direction.

        Args:
            field: The field to order by, e.g. citation_count.
            reverse: Order from high to low.

        """

        def sort_key(r: Any) -> Any:
            value = getattr(r, field)
            return value if value is not None else 0

        not_none = [r for r in self.root if getattr(r, field) is not None]
        none_values = [r for r in self.root if getattr(r, field) is None]

        return SearchResults(
            sorted(not_none, key=sort_key, reverse=reverse) + none_values
        )

    def top_cited(self, n: int = 10) -> SearchResults:
        """Return the n most cited hits."""
        return self.sort_by("citation_count", reverse=True).limit(n)

    def most_recent(self, n: int = 10) -> SearchResults:
        """Return the n most recently published (or updated) hits."""
        dated = [r for r in self.root if (r.published_at or r.updated_at) is not None]
        undated = [r for r in self.root if (r.published_at or r.updated_at) is None]
        ordered = sorted(
            dated,
            key=lambda r: r.published_at or r.updated_at or "",
            reverse=True,
        )
        return SearchResults(ordered + undated).limit(n)


class AuthorProjectsResponse(BaseModel):
    """All datasets linked to an author (search-card-compatible rows)."""

    q: str | None = None
    total: int = 0
    results: list[SearchResult] = []
    institutes: list[InstituteFacet] = []


class ProjectSummaryResult(BaseModel):
    accession: str
    title: str
    description: str | None = None
    organisms: list[str] | None = None


class ProjectSummaryResultList(BaseContainer[ProjectSummaryResult]):
    pass


class GeneCorruptionInfo(BaseModel):
    """
    Excel gene-symbol-to-date autocorrupt scan result for one file.

    A file absent from SupplementaryFile.gene_corruption is unscanned, not
    clean.
    """

    n_hits: int
    kinds: dict[str, int] | None = None
    examples: list[list[Any]] | None = None
    checked_at: str | None = None


class ScannedSupplementaryFile(BaseModel):
    """
    One row of GET /project/{accession}/supplementary.

    Named apart from `SupplementaryFile`, which is built from raw GEO/AE
    archive XML and has different fields.
    """

    accession: str
    source: str
    url: str
    filename: str
    path: str
    download_command: str
    gene_corruption: GeneCorruptionInfo | None = None


class SupplementaryFilesResult(BaseModel):
    accession: str
    source: str
    total_files: int
    files: list[ScannedSupplementaryFile] = []


class ProjectMetadataRelation(BaseModel):
    type: str | None = Field(alias="@type", default=None)
    target: str | None = Field(alias="@target", default=None)


class ProjectMetadataNeighbor(BaseModel):
    x_2d: float | None = None
    x_3d: float | None = None
    y_2d: float | None = None
    y_3d: float | None = None
    z_3d: float | None = None
    source: str
    accession: str


class ProjectMetadataResult(BaseModel):
    accession: str
    alias: list[str] = []
    title: str
    # GEO/GEA send summary and SRA sends abstract, as in the frontend fallback.
    summary: str | None = Field(
        default=None,
        validation_alias=AliasChoices("summary", "abstract"),
    )
    overall_design: str | list[str] | None = None  # GEA sends a list of protocols
    pubmed_ids: list[str] = Field(alias="pubmed_id", default=[])
    publications: list[Publication] | None = None
    samples_ref: list[str] = []
    series_type: list[str] = []
    # GEA routes from E-GEAD series to runs only through its BioProject.
    bioproject: str | None = None
    relations: list[ProjectMetadataRelation] = Field(alias="relation", default=[])
    neighbors: list[ProjectMetadataNeighbor] = []
    supplementary_data: list[tuple[str, str]] = []
    published_at: str | None = None
    updated_at: str | None = None
    organisms: list[str] | None = None
    pmid: str | None = None
    publication_title: str | None = None
    journal: str | None = None
    doi: str | None = None
    authors: str | None = None
    citation_count: int = 0
    center_name: str | None = None
    country_code: str | None = None
    is_single_cell: bool | None = None
    single_cell_modality: str | None = None
    has_long_read: bool | None = None
    has_enriched: bool | None = None
    linked_accessions: list[str] = []
    submitter_alias: str | None = None
    library_strategies: list[str] = []

    @field_validator("supplementary_data", mode="before")
    @classmethod
    def _flatten_supplementary_data(cls, v: Any) -> list[tuple[str, str]]:
        # GEO uses {"#text": url, "@type": kind}. DDBJ/GEA uses {"url", "name"}.
        out: list[tuple[str, str]] = []
        for item in v or []:
            if not isinstance(item, dict):
                continue
            url = item.get("#text") or item.get("url")
            if url:
                out.append((url, item.get("@type") or item.get("name") or ""))
        return out

    @field_validator(
        "alias",
        "linked_accessions",
        "library_strategies",
        "relations",
        "neighbors",
        "samples_ref",
        "series_type",
        "supplementary_data",
        "pubmed_ids",
        mode="before",
    )
    @classmethod
    def _null_to_empty_list(cls, v: Any) -> list:
        if not v:
            return []
        if isinstance(v, str):  # GEA sends some list fields as a bare string
            return [v]
        return v

    @field_validator("citation_count", mode="before")
    @classmethod
    def _citation_count_or_zero(cls, v: Any) -> int:
        return v or 0  # GEA/GSA send null

    @field_validator("authors", mode="before")
    @classmethod
    def _normalize_authors(cls, v: Any) -> Any:
        return _join_authors(v)

    @field_validator("relations", mode="before")
    @classmethod
    def _filter_invalid_relations(cls, v: Any) -> list:
        if not v:
            return []

        return [
            item
            for item in v
            if isinstance(item, dict) and item.get("@type") and item.get("@target")
        ]


class ProjectCrossReferenceResult(BaseModel):
    accession: str
    link_type: str
    source: str
    # via_pmid marks a publication match, which can cover different samples.
    via_pmid: str | None = None
    title: str | None = None


class ProjectCrossReferenceList(BaseContainer[ProjectCrossReferenceResult]):
    pass


class ProjectCrossReferenceResponse(BaseModel):
    accession: str
    xref: ProjectCrossReferenceList


class ProjectLLMEnrichedSampleMetadataResult(BaseModel):
    sample: str
    age: str | None = None
    sex: str | None = None
    ethnicity: str | None = None
    phenotype: str | None = None
    cell_type: str | None = None
    tissue: str | None = None
    strain: str | None = None
    disease: str | None = None
    assay: str | None = None
    assay_category: str | None = None
    cell_line: str | None = None
    treatment: str | None = None
    development_stage: str | None = None
    sample_type: str | None = None
    genetic_modification: str | None = None
    organism: str | None = None
    taxid: str | None = None
    tissue_primary_site: str | None = None
    tissue_site_type: str | None = None
    cell_count: int | None = None
    gene_count: int | None = None
    cell_count_estimated: int | None = None
    disease_ontology_id: str | None = None
    disease_ontology_name: str | None = None
    tissue_ontology_id: str | None = None
    tissue_ontology_name: str | None = None
    cell_type_ontology_id: str | None = None
    cell_type_ontology_name: str | None = None
    assay_ontology_id: str | None = None
    assay_ontology_name: str | None = None
    development_stage_ontology_id: str | None = None
    development_stage_ontology_name: str | None = None


class ProjectLLMEnrichedSampleMetadataResults(
    BaseContainer[ProjectLLMEnrichedSampleMetadataResult]
):
    pass


class ProjectLLMEnrichedSampleMetadataResponse(BaseModel):
    accession: str
    # GSA projects carry no title
    title: str | None = None
    n_samples: int
    single_cell_modality: str | None = None
    version: str
    samples: ProjectLLMEnrichedSampleMetadataResults


class StudyExperimentsResult(BaseModel):
    accession: str
    title: str | None = None
    design_description: str | None = None
    # library/platform fields are null for some archives (e.g. GSA experiments)
    library_layout: str | None = None
    library_name: str | None = None
    library_selection: str | None = None
    library_source: str | None = None
    library_strategy: str | None = None
    samples: list[str] = []
    platform: str | None = None
    instrument_model: str | None = None
    submission: str | None = None

    @field_validator("samples", mode="before")
    @classmethod
    def _null_samples_to_list(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, str):
            return [v]
        return v


class StudyExperimentsResults(BaseContainer[StudyExperimentsResult]):
    pass


class AccessionClassification(BaseModel):
    accession: str
    valid: bool
    kind: str | None = None
    entity: str | None = None
    database: str | None = None
    archive: str | None = None


# best host first. Mirrors the R client's .run_modes.
RUN_MODES: dict[str, tuple[str, ...]] = {
    "fastq": ("fastq_ftp",),
    "sra": ("ncbi_sra_url_aws", "ncbi_sra_normalized_url", "sra_ftp"),
    "sra_lite": ("ncbi_sra_lite_url", "ncbi_sra_url"),
}
# fastq needs no conversion. SRA lite bins quality scores.
RUN_AUTO_ORDER = ("fastq", "sra", "sra_lite")
# requester-pays buckets bill the caller
_REQUESTER_PAYS = ("s3", "gcs")
# archive-owned copies publish checksums. NCBI SRA copies do not.
_RUN_MD5_OF = {"fastq_ftp": "fastq_md5", "sra_ftp": "sra_md5"}
_RUN_BYTES_OF = {
    "fastq_ftp": "fastq_bytes",
    "sra_ftp": "sra_bytes",
    "ncbi_sra_url_aws": "ncbi_sra_normalized_bytes",
    "ncbi_sra_normalized_url": "ncbi_sra_normalized_bytes",
    "ncbi_sra_lite_url": "ncbi_sra_lite_bytes",
    "ncbi_sra_url": "ncbi_sra_lite_bytes",
}


def check_run_mode(mode: str | None) -> None:
    """Raise unless `mode` is a download mode, or None for the automatic choice."""
    if mode is None or mode in RUN_MODES:
        return
    if mode in _REQUESTER_PAYS:
        msg = (
            f"{mode!r} names the same reads in a requester-pays bucket, which an "
            "anonymous download cannot fetch. Use 'sra' for the same copy over HTTPS."
        )
    else:
        msg = f"mode must be one of {', '.join(RUN_MODES)}, or None; not {mode!r}."
    raise ValueError(msg)


def _split_run_field(value: object) -> list[str]:
    return [part.strip() for part in str(value).split(";")] if value else []


class RunFile(BaseModel):
    """One file of one run: where it is served, its name on disk, size, checksum."""

    run: str
    mode: str
    url: str
    name: str
    bytes: int | None = None
    md5: str | None = None


class StudyRunsResult(BaseModel):
    run_accession: str
    experiment_accession: str
    study_accession: str | None = None
    library_layout: str | None = None  # null for some ENA/DDBJ runs
    run_alias: str | None = None
    fastq_ftp: str | None = None
    fastq_bytes: str | None = None
    fastq_md5: str | None = None
    sra_ftp: str | None = None
    sra_bytes: str | None = None
    sra_md5: str | None = None
    ncbi_sra_url: str | None = None
    ncbi_sra_url_aws: str | None = None
    ncbi_sra_normalized_url: str | None = None
    ncbi_sra_normalized_bytes: int | None = None
    ncbi_sra_lite_url: str | None = None
    ncbi_sra_lite_bytes: str | None = None
    ncbi_sra_lite_s3_url: str | None = None
    ncbi_sra_lite_gs_url: str | None = None

    def _per_file(self, column: str | None, n: int) -> list[str | None]:
        # trust a per-file list only where it lines up with the URL list
        parts = _split_run_field(getattr(self, column)) if column else []
        return list(parts) if len(parts) == n else [None] * n

    def files(self, mode: str | None = None) -> list[RunFile]:
        """
        Return the files this run downloads as in `mode`, `[]` if not served so.

        `mode=None` takes the first of fastq, sra and sra_lite the run offers.
        A paired run lists both mates. `bytes`/`md5` are `None` where the archive
        publishes none. NCBI copies carry no checksum.
        """
        check_run_mode(mode)
        for m in (mode,) if mode else RUN_AUTO_ORDER:
            for column in RUN_MODES[m]:
                urls = _split_run_field(getattr(self, column))
                if not urls:
                    continue
                n = len(urls)
                sizes = self._per_file(_RUN_BYTES_OF.get(column), n)
                md5s = self._per_file(_RUN_MD5_OF.get(column), n)
                if m == "fastq":
                    names = [u.rsplit("/", 1)[-1] for u in urls]
                elif n == 1:
                    names = [f"{self.run_accession}.sra"]
                else:
                    names = [f"{self.run_accession}_{i}.sra" for i in range(1, n + 1)]
                return [
                    RunFile(
                        run=self.run_accession,
                        mode=m,
                        url=url,
                        name=name,
                        bytes=int(size) if size and size.isdigit() else None,
                        md5=md5 or None,
                    )
                    for url, name, size, md5 in zip(
                        urls, names, sizes, md5s, strict=True
                    )
                ]
        return []


class StudyRunsResults(BaseContainer[StudyRunsResult]):
    def files(self, mode: str | None = None) -> list[RunFile]:
        """Return every run's files in `mode`. Runs not served that way add none."""
        return [f for r in self for f in r.files(mode)]

    def total_bytes(self, mode: str | None = None) -> int:
        """Bytes across every run's files in `mode`. Files without a size add 0."""
        return sum(f.bytes or 0 for f in self.files(mode))

    def formats(self) -> dict[str, int]:
        """How many runs are served in each download mode."""
        # a set URL column is enough, so no RunFiles are built
        return {
            m: sum(
                1
                for r in self
                if any(_split_run_field(getattr(r, c)) for c in RUN_MODES[m])
            )
            for m in RUN_MODES
        }


class StudyRunsResponse(BaseModel):
    total_runs: int
    paired_runs: int
    single_runs: int
    total_fastq_bytes: int
    runs: StudyRunsResults


class ExperimentRunsResponse(BaseModel):
    experiment_accession: str
    total: int = 0
    runs: StudyRunsResults


class ExperimentSampleOrganism(BaseModel):
    text: str = Field(alias="#text")
    taxonomy_id: str = Field(alias="@taxid")


class ExperimentSampleChannel(BaseModel):
    source: str = Field(alias="Source")
    molecule: str | None = Field(alias="Molecule", default=None)
    organism: ExperimentSampleOrganism | None = Field(alias="Organism", default=None)
    organisms: list[ExperimentSampleOrganism] = []
    position: int = Field(alias="@position")
    characteristics: dict[str, str] = Field(alias="Characteristics")
    growth_protocol: str | None = None
    extract_protocol: str | None = None
    treatment_protocol: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_organisms(cls, data: Any) -> Any:
        # GEO sends one Organism per channel, or a list for mixed-species channels.
        if not isinstance(data, dict):
            return data
        raw = data.get("Organism")
        items = raw if isinstance(raw, list) else [raw] if raw else []
        return {**data, "Organism": items[0] if items else None, "organisms": items}

    @field_validator("characteristics", mode="before")
    @classmethod
    def _flatten_characteristics(cls, v: Any) -> dict[str, str]:
        if isinstance(v, dict):  # single characteristic is not wrapped in a list
            v = [v]
        result: dict[str, str] = {}
        for item in v or []:
            result[item["@tag"]] = item["#text"]
        return result


class ExperimentSample(BaseModel):
    accession: str
    title: str
    description: str | None = None
    sample_type: str | None = None
    channel_count: int
    channels: list[ExperimentSampleChannel]
    platform_ref: str | None = None
    supplementary_data: list[str] = []
    hybridization_protocol: str | None = None
    scan_protocol: str | None = None
    published_at: str | None = None
    updated_at: str | None = None

    @field_validator("supplementary_data", mode="before")
    @classmethod
    def _flatten_supplementary_data(cls, v: Any) -> list[str]:
        if not v:
            return []
        if isinstance(v, dict):  # single file is not wrapped in a list
            v = [v]
        return [item["#text"] for item in v]


class ExperimentSampleList(BaseContainer[ExperimentSample]):
    pass


class SampleMetadataResult(BaseModel):
    accession: str
    alias: str | None = None
    title: str | None = None
    description: str | None = None
    scientific_name: str | None = None
    taxon_id: int | None = None
    submission: str | None = None
    external_ids: dict | None = Field(alias="external_id", default=None)
    links: dict | None = None
    attributes: dict | None = Field(alias="attributes_json", default=None)

    @field_validator("external_ids", "attributes", "links", mode="before")
    @classmethod
    def _parse_json_str(cls, v: Any) -> Any:
        if isinstance(v, str):
            return json.loads(v)
        return v


class BioprojectResolution(BaseModel):
    """The `/prj/{accession}` envelope resolving a BioProject to its study."""

    model_config = ConfigDict(extra="ignore")

    project_accession: str | None = None


class SampleDetailedMetadata(BaseModel):
    sample_type: str
    project: ProjectMetadataResult | None = None
    project_accession: str | None = None
    sample: SampleMetadataResult | None = None
    experiment: StudyExperimentsResult | list[StudyExperimentsResult] | None = None
    runs: list[StudyRunsResult] | None = None


# GEO sample-detail is channel-shaped, unlike SRA sample-detail.
class GeoSampleDetailedMetadata(BaseModel):
    sample_type: str
    project: ProjectMetadataResult
    project_accession: str | None = None
    sample: ExperimentSample
    experiment: StudyExperimentsResult | list[StudyExperimentsResult] | None = None
    runs: list[StudyRunsResult] | None = None


class OntologyName(BaseModel):
    """One term in the ontology graph and the source IDs it carries."""

    model_config = ConfigDict(extra="allow")

    name: str
    # Source CURIEs: UBERON:0002107, MeSH:D008099, HGNC:5, CVCL_0030.
    xrefs: list[str] = []
    # Sent for children only. A synonym is the same node, so it never has any.
    has_children: bool = False


class OntologyHit(OntologyName):
    """One term a fuzzy name search found, with the index's relevance score."""

    score: float = 0.0


class OntologySearchResult(BaseModel):
    """Terms whose names resemble a query, best first."""

    model_config = ConfigDict(extra="allow")

    query: str = ""
    terms: list[OntologyHit] = []


class OntologyTerm(BaseModel):
    """
    Ontology graph entry for one term.

    `synonyms` is the MAPS_TO cluster within `max_hops`. `children` are direct
    hierarchy children, or None when skipped. Server caps are in `synonym_total`
    and `children_truncated`.
    """

    model_config = ConfigDict(extra="allow")

    name: str
    xrefs: list[str] = []
    has_children: bool = False
    synonyms: list[OntologyName] = []
    synonym_total: int = 0
    children: list[OntologyName] | None = None
    children_truncated: bool = False
    max_hops: int | None = None
    took_ms: float | None = None

    @property
    def sources(self) -> list[str]:
        """The ontologies behind this term: the prefix of each xref, deduped."""
        seen = {x.split(":")[0].split("_")[0] for x in self.xrefs}
        return sorted(seen)


class SimilarStudy(BaseModel):
    """One precomputed nearest neighbor of a study in embedding space."""

    model_config = ConfigDict(extra="allow")

    accession: str
    distance: float | None = None
    title: str | None = None
    organisms: list[str] = []
    source: str | None = None

    @field_validator("organisms", mode="before")
    @classmethod
    def _null_to_empty_list(cls, v: Any) -> list:
        return v or []


class SimilarStudies(BaseContainer[SimilarStudy]):
    """Studies closest to a given accession in embedding space."""

    def __init__(self, root: list[SimilarStudy], /, **kwargs: Any) -> None:
        super().__init__(root)
        self.__dict__["accession"] = kwargs.get("accession")

    @property
    def accession(self) -> str | None:
        """The seed accession whose neighbors were retrieved."""
        return self.__dict__["accession"]


class SimilarStudiesResponse(BaseModel):
    """The `/project/{accession}/similar` envelope."""

    model_config = ConfigDict(extra="ignore")

    accession: str | None = None
    total: int = 0
    similar: list[SimilarStudy] = []


class ConvertedAccession(BaseModel):
    """One accession's cross-archive resolution and existence check."""

    model_config = ConfigDict(extra="allow")

    input: str
    valid: bool = False
    exists: bool = False
    kind: str | None = None
    database: str | None = None
    project: str | None = None
    related: dict[str, list[str]] = {}
    inferred: list[dict[str, Any]] | None = None
    targets: list[str] | None = None

    @field_validator("related", mode="before")
    @classmethod
    def _null_to_empty_dict(cls, v: Any) -> dict:
        return v or {}


class ConvertedAccessions(BaseContainer[ConvertedAccession]):
    """Cross-archive conversion results for one or more accessions."""


class ConvertAccessionsResponse(BaseModel):
    """The `POST /convert` envelope."""

    model_config = ConfigDict(extra="ignore")

    total: int = 0
    results: list[ConvertedAccession] = []


class LastUpdatedSource(BaseModel):
    """Latest indexed release timestamp for one archive."""

    source: str
    last_updated: str | None = None


class LastUpdated(BaseContainer[LastUpdatedSource]):
    """Index freshness per archive, with overall timestamp and server version."""

    def __init__(self, root: list[LastUpdatedSource], /, **kwargs: Any) -> None:
        super().__init__(root)
        self.__dict__["last_updated"] = kwargs.get("last_updated")
        self.__dict__["server_version"] = kwargs.get("server_version")

    @property
    def last_updated(self) -> str | None:
        """Most recent timestamp across the queried archive(s)."""
        return self.__dict__["last_updated"]

    @property
    def by_source(self) -> dict[str, str | None]:
        """Per-archive latest timestamps."""
        return {r.source: r.last_updated for r in self.root}

    @property
    def server_version(self) -> str | None:
        """Deployed backend version string."""
        return self.__dict__["server_version"]


class LastUpdatedResponse(BaseModel):
    """The `/stats/last-updated` envelope."""

    model_config = ConfigDict(extra="ignore")

    db: str | None = None
    last_updated: str | None = None
    by_source: dict[str, str | None] | None = None
    server_version: str | None = None
