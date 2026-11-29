"""Models for search aids and filter vocabularies (`/search/*`, `/filters/*`)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from seqout.models.models import BaseContainer, TotalContainer


class SuggestedCorrection(BaseModel):
    """One misspelt word and the word the index suggests for it."""

    model_config = ConfigDict(extra="allow")

    original: str | None = None
    suggested: str | None = None
    distance: int | None = None


class SearchSuggestion(BaseModel):
    """One corrected spelling of a whole query."""

    model_config = ConfigDict(extra="allow")

    corrected_query: str
    corrections: list[SuggestedCorrection] = []


class SearchSuggestions(BaseContainer[SearchSuggestion]):
    """Corrected spellings of a query, empty when it needs no correction."""


class SearchSuggestResponse(BaseModel):
    """The `/search/suggest` envelope."""

    model_config = ConfigDict(extra="ignore")

    suggestions: list[SearchSuggestion] = []


class SearchFacetBucket(BaseModel):
    """One value of one `/search/facets` facet, as the server sends it."""

    model_config = ConfigDict(extra="ignore")

    value: str | None = None
    count: int = 0
    score: float = 0.0


class SearchFacetsResponse(BaseModel):
    """The `/search/facets` envelope: buckets per facet, plus the match total."""

    model_config = ConfigDict(extra="ignore")

    facets: dict[str, list[SearchFacetBucket]] = {}
    total: int | None = None
    max_rank: float | None = None


class SearchFacetValue(BaseModel):
    """One facet value of a search's match set. `score` sums the match rank."""

    facet: str
    value: str | None = None
    count: int = 0
    score: float = 0.0


class SearchFacetCounts(TotalContainer[SearchFacetValue]):
    """Facet counts over a search's full match set, with `total` and `max_rank`."""

    def __init__(self, root: list[SearchFacetValue], /, **kwargs: Any) -> None:
        super().__init__(root, **kwargs)
        self.__dict__["max_rank"] = kwargs.get("max_rank")

    @property
    def max_rank(self) -> float | None:
        """The best match rank in the set. It is 0 or None without a query."""
        return self.__dict__["max_rank"]


class FilterValue(BaseModel):
    """One value a search filter accepts, with its record count."""

    model_config = ConfigDict(extra="allow")

    value: str | None = None
    count: int | None = None


class FilterValues(TotalContainer[FilterValue]):
    """Values a search filter accepts. `total` is how many the server knows."""


class FilterValuesResponse(BaseModel):
    """The `{total, values}` envelope every `/filters/*` endpoint returns."""

    model_config = ConfigDict(extra="ignore")

    total: int | None = None
    values: list[FilterValue] = []


class Organism(BaseModel):
    """One organism on record, with its common name when asked for."""

    model_config = ConfigDict(extra="allow")

    scientific_name: str | None = None
    common_name: str | None = None


class Organisms(BaseContainer[Organism]):
    """Every organism recorded across archives."""

    def __init__(self, root: list[Organism], /, **kwargs: Any) -> None:
        super().__init__(root)
        self.__dict__["common_names"] = kwargs.get("common_names", False)

    def to_dict(self) -> list[dict]:
        """Return the records, with `common_name` only when it was asked for."""
        if self.__dict__["common_names"]:
            return super().to_dict()
        return [{"scientific_name": r.scientific_name} for r in self.root]


class OrganismsResponse(BaseModel):
    """The `/organisms` envelope: bare names, or name records with common names."""

    model_config = ConfigDict(extra="ignore")

    organisms: list[str | Organism] = []


class AssayValue(BaseModel):
    """One assay value and its study count, at level `assay_l1` or `assay_l2`."""

    model_config = ConfigDict(extra="allow")

    level: str
    value: str | None = None
    count: int | None = None


class AssayValues(BaseContainer[AssayValue]):
    """Both assay levels, told apart by the `level` column."""


class AssayFiltersResponse(BaseModel):
    """The two assay groups of `/stats/global-contribution-filters`."""

    model_config = ConfigDict(extra="ignore")

    assay_l1: list[FilterValue] = []
    assay_l2: list[FilterValue] = []


class PlatformCount(BaseModel):
    """One sequencing platform, with its record count in each archive."""

    model_config = ConfigDict(extra="ignore")

    platform: str | None = None
    display_name: str | None = None
    total: int | None = None
    geo: int | None = None
    sra: int | None = None
    ena: int | None = None
    gsa: int | None = None
    dra: int | None = None
    gea: int | None = None


class PlatformCounts(BaseContainer[PlatformCount]):
    """Sequencing platforms and their per-archive record counts."""


class PlatformsResponse(BaseModel):
    """The `/platforms` envelope."""

    model_config = ConfigDict(extra="ignore")

    platforms: list[PlatformCount] = []


class SearchInvestigator(BaseModel):
    """One investigator ranked behind a search query."""

    model_config = ConfigDict(extra="allow")

    name: str | None = None
    n_projects: int = 0
    n_papers: int = 0
    center_name: str | None = None


class SearchInvestigators(TotalContainer[SearchInvestigator]):
    """Investigators ranked behind a search query."""

    def __init__(self, root: list[SearchInvestigator], /, **kwargs: Any) -> None:
        super().__init__(root, **kwargs)
        self.__dict__["matched_projects"] = kwargs.get("matched_projects")
        self.__dict__["scoped_projects"] = kwargs.get("scoped_projects")
        self.__dict__["covered_projects"] = kwargs.get("covered_projects")
        self.__dict__["senior_only"] = kwargs.get("senior_only")

    @property
    def matched_projects(self) -> int | None:
        """Projects that match the query before scoping filters."""
        return self.__dict__["matched_projects"]

    @property
    def scoped_projects(self) -> int | None:
        """Matched projects remaining after filters."""
        return self.__dict__["scoped_projects"]

    @property
    def covered_projects(self) -> int | None:
        """Scoped projects with PubMed author metadata."""
        return self.__dict__["covered_projects"]

    @property
    def senior_only(self) -> bool | None:
        """Whether only senior (last) authors were counted."""
        return self.__dict__["senior_only"]


class SearchInvestigatorsResponse(BaseModel):
    """The `/search/investigators` envelope."""

    model_config = ConfigDict(extra="ignore")

    investigators: list[SearchInvestigator] = []
    matched_projects: int | None = None
    scoped_projects: int | None = None
    covered_projects: int | None = None
    senior_only: bool | None = None
    total: int | None = None


class EnrichedColumn(BaseModel):
    """Coverage summary for one harmonised sample column."""

    model_config = ConfigDict(extra="allow")

    name: str
    filled: int | None = None
    distinct: int | None = None


class EnrichedColumns(BaseContainer[EnrichedColumn]):
    """Harmonised sample columns available to `sample_search()`."""

    def __init__(self, root: list[EnrichedColumn], /, **kwargs: Any) -> None:
        super().__init__(root)
        self.__dict__["enriched_projects"] = kwargs.get("enriched_projects")
        self.__dict__["enriched_samples"] = kwargs.get("enriched_samples")

    @property
    def enriched_projects(self) -> int | None:
        """Total projects with harmonised sample metadata."""
        return self.__dict__["enriched_projects"]

    @property
    def enriched_samples(self) -> int | None:
        """Total harmonised samples across the corpus."""
        return self.__dict__["enriched_samples"]


class EnrichedStatsResponse(BaseModel):
    """The `/stats/enriched` envelope."""

    model_config = ConfigDict(extra="ignore")

    enriched_projects: int | None = None
    enriched_samples: int | None = None
    columns: list[EnrichedColumn] = []


class EnrichedColumnValuesResponse(BaseModel):
    """The `/stats/enriched/{column}` envelope."""

    model_config = ConfigDict(extra="ignore")

    column: str | None = None
    values: list[FilterValue] = []
