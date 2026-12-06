"""Accession-first lazy access through Dataset and ShortNames."""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from functools import cached_property
from typing import TYPE_CHECKING, Any

import pandas as pd

from seqout.exception import SeqoutError
from seqout.models.api_models import StudyExperimentsResults, StudyRunsResults

if TYPE_CHECKING:
    from seqout.models.api_models import (
        AccessionClassification,
        AuthorProjectsResponse,
        ProjectCrossReferenceList,
        ProjectMetadataResult,
        ProjectSummaryResultList,
        Publication,
        PublicationLookupResult,
    )

# Mirrors the backend classifier. E-GEAD-N and PRJC/SAMC overlap broader shapes.
_ENTITY_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^GSE\d+$"), "series"),
    (re.compile(r"^GSM\d+$"), "sample"),
    (re.compile(r"^[SED]RP\d+$"), "study"),
    (re.compile(r"^[SED]RX\d+$"), "experiment"),
    (re.compile(r"^[SED]RS\d+$"), "sample"),
    (re.compile(r"^[SED]RR\d+$"), "run"),
    (re.compile(r"^[SED]RA\d+$"), "submission"),
    (re.compile(r"^SAM[A-Z]*\d+$"), "biosample"),
    (re.compile(r"^E-GEAD-\d+$"), "series"),
    (re.compile(r"^E-[A-Z]{4}-\d+$"), "series"),
    (re.compile(r"^PRJ[A-Z]+\d+$"), "study"),
    (re.compile(r"^(CRA|HRA)\d+$"), "study"),
    (re.compile(r"^(CRR|HRR)\d+$"), "run"),
    (re.compile(r"^(CRX|HRX)\d+$"), "experiment"),
    (re.compile(r"^(CRS|HRS)\d+$"), "sample"),
)

_SHAPES = (
    "GSE/GSM (GEO), SRP/SRX/SRS/SRR (SRA), ERP/DRP (ENA, DDBJ), "
    "CRA/HRA/CRX/HRX/CRR/HRR/CRS/HRS (GSA), E-MTAB-N and E-GEAD-N "
    "(ArrayExpress, GEA), PRJ and SAM (BioProject, BioSample)"
)

# (prefixes, entity, database) as the backend classifier answers. First match wins
_ACCESSION_TABLE: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("GSE",), "series", "geo"),
    (("E-",), "experiment", "arrayexpress"),
    (("PRJ", "CRA", "HRA"), "bioproject", "bioproject"),
    (("SRP", "ERP", "DRP"), "study", "sra"),
    (("SRX", "ERX", "DRX", "CRX", "HRX"), "experiment", "sra"),
    (("SRR", "ERR", "DRR", "CRR", "HRR"), "run", "sra"),
    (("GSM",), "sample", "geo"),
    (("SRS", "ERS", "DRS", "CRS", "HRS", "SAM"), "sample", "sra"),
)


def _prefixes(*rows: tuple[str, str]) -> tuple[str, ...]:
    """Prefixes of the named (entity, database) rows of the table."""
    return tuple(p for ps, e, d in _ACCESSION_TABLE if (e, d) in rows for p in ps)


_STUDY_PREFIXES = _prefixes(("study", "sra"), ("bioproject", "bioproject"))
_GEO_PREFIXES = _prefixes(("series", "geo"), ("experiment", "arrayexpress"))
_RUN_PREFIXES = _prefixes(("run", "sra"))
_EXP_PREFIXES = _prefixes(("experiment", "sra"))
# the Parquet dump resolves a GSM elsewhere, so its sample set leaves GEO out
_ARCHIVE_SAMPLE_PREFIXES = _prefixes(("sample", "sra"))
_SAMPLE_PREFIXES = _prefixes(("sample", "geo"), ("sample", "sra"))
_ROOT_ENTITIES = ("series", "study")


def _call(client: Any, name: str, *args: Any, **kwargs: Any) -> Any:
    """Call a client method, with a clear error when the backend lacks it."""
    fn = getattr(client, name, None)
    if fn is None:
        short = name.removeprefix("fetch_").removeprefix("project_")
        msg = (
            f"{short} is not available on the parquet backend "
            f"(no such table in the dump). Use the API backend for it: "
            f"connect() instead of connect('parquet')."
        )
        raise SeqoutError(msg)
    return fn(*args, **kwargs)


def _kind(accession: str) -> str | None:
    """Name what an accession refers to, offline. None if unrecognised."""
    up = accession.strip().upper()
    for pattern, entity in _ENTITY_PATTERNS:
        if pattern.match(up):
            return entity
    return None


def dump_records(records: Any) -> list[dict[str, Any]]:
    """Give the rows of a result container; an empty result has no rows."""
    return records.model_dump(mode="json") if records else []


def _unwrap(value: Any) -> Any:
    """Read a list of one mapping as that mapping (a one-channel GEO sample)."""
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], dict):
        value = value[0]
    if isinstance(value, dict):
        return {k: _unwrap(v) for k, v in value.items()}
    return value


def _lift(value: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, inner in value.items():
        if isinstance(inner, dict):
            out |= _lift(inner, f"{prefix}{key}.")
        else:
            out[f"{prefix}{key}"] = inner
    return out


def flatten_records(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Lift each nested mapping into outer.inner columns; other lists stay whole."""
    # pandas makes an integer column with a missing value float
    flat = [_lift(_unwrap(r)) for r in rows]
    columns = dict.fromkeys(k for r in flat for k in r)
    return [{c: r.get(c) for c in columns} for r in flat]


def _sample_key(row: dict[str, Any]) -> Any:
    """
    Name the sample of one row of any of the three sources.

    A sequence archive lists experiments, each with the one sample it reads.
    """
    for column in ("sample", "sample_accession"):
        if row.get(column):
            return row[column]
    samples = row.get("samples")
    if isinstance(samples, list) and len(samples) == 1:
        return samples[0]
    return row.get("accession")


def join_samples(
    dataset: Dataset, *, enriched: bool = True, pentimento: bool = True
) -> pd.DataFrame:
    """Join the submitted sample fields with the wanted sources on the sample."""
    # a GEO series names its samples alike in all three sources
    geo = dataset.geo
    switch = geo and geo != dataset.project
    ds = Dataset(dataset._sq, geo) if switch else dataset  # noqa: SLF001
    # column prefix: the Dataset field that gives the rows
    sources = {"submitted": "samples"}
    if enriched:
        sources["enriched"] = "enriched"
    if pentimento:
        sources["pentimento"] = "single_cell"
    ds.project  # noqa: B018 - resolve once, before the threads need it
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        fetched = list(pool.map(lambda name: getattr(ds, name), sources.values()))
    out = pd.DataFrame({"sample": pd.Series(dtype=object)})
    for prefix, records in zip(sources, fetched, strict=True):
        part = pd.DataFrame(
            [
                {"sample": _sample_key(r)} | {f"{prefix}.{k}": v for k, v in r.items()}
                for r in flatten_records(dump_records(records))
            ],
            dtype=object,
        )
        if not part.empty:
            part = part.drop_duplicates(subset=["sample"], keep="first")
            out = out.merge(part, on="sample", how="outer", sort=False)
    # None, not NaN, marks a sample that a source does not have
    return out.astype(object).where(out.notna(), None)


class Dataset:
    """
    Lazy fields reachable from one accession.

        d = sq.get("GSE168652")
        d.meta       # project metadata
        d.samples    # GEO samples here, SRA experiments elsewhere
        d.runs       # follows the link to the SRA study
        d.pubs       # publications
    """

    def __init__(self, client: Any, accession: str) -> None:
        self._sq = client
        self.accession = accession.strip()
        self.kind = _kind(self.accession)
        if self.kind is None:
            msg = (
                f"{self.accession!r} is not an accession this library recognises. "
                f"Expected one of: {_SHAPES}. "
                f"To search for it as text instead, use sq.search({self.accession!r})."
            )
            raise SeqoutError(msg)

    def __repr__(self) -> str:
        return f"Dataset({self.accession!r}, kind={self.kind!r})"

    def _call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        return _call(self._sq, name, *args, **kwargs)

    @cached_property
    def project(self) -> str:
        """
        The study / series this accession belongs to (itself, if it is one).

        Raises when the archive exposes no path from this accession to its
        study. The message says what was tried.
        """
        if self.kind in _ROOT_ENTITIES:
            if self.accession.upper().startswith("PRJ"):
                resolver = getattr(self._sq, "resolve_bioproject", None)
                if resolver is not None:
                    found = resolver(self.accession)
                    if found:
                        return found
            return self.accession
        if self.accession.upper().startswith("GSM"):
            found = self._sq.gsm_series(self.accession)
        else:
            found = self._sq.resolve_study(self.accession)
        if found:
            return found
        msg = (
            f"could not find the study that {self.accession} "
            f"(a {self.kind}) belongs to. Nothing links it back: the archive "
            f"serves no parent for this accession and it is not in the search "
            f"index. Start from the study or series accession instead, or call "
            f"sq.search({self.accession!r}) to look for it."
        )
        raise SeqoutError(msg)

    @cached_property
    def sra(self) -> str | None:
        """The archive study that holds the sequencing runs (SRP/ERP/PRJ)."""
        project = self.project
        if project.upper().startswith(_STUDY_PREFIXES):
            return project
        return self._sq.linked_study(project)

    @cached_property
    def geo(self) -> str | None:
        """The series that holds the processed and supplementary files (GSE, E-)."""
        project = self.project
        if project.upper().startswith(_GEO_PREFIXES):
            return project
        return self._sq.linked_geo(project)

    @cached_property
    def meta(self) -> ProjectMetadataResult:
        """Project metadata for this accession's root."""
        return self._sq.fetch_project_metadata(self.project)

    def _samples_of(self, accession: str) -> Any:
        # GEO/AE/GEA list channel samples. Other archives list experiments.
        if accession.upper().startswith(_GEO_PREFIXES):
            return self._sq.fetch_samples(accession)
        return self._sq.fetch_study_experiments(accession)

    @cached_property
    def samples(self) -> Any:
        """
        Per-sample records from the native archive or linked archive.

        GEO and ArrayExpress list channel samples. Sequence archives list
        experiments. Empty native results fall back to the linked archive.
        """
        native = self._samples_of(self.project)
        if len(native):
            return native
        other = self.geo if self.sra == self.project else self.sra
        if other and other != self.project:
            return self._samples_of(other)
        return native

    def _detail_or_none(self) -> Any:
        """Fetch the child detail envelope when the backend supports it."""
        if self.kind not in ("sample", "experiment", "biosample"):
            return None
        name = (
            "fetch_geo_sample_detailed_metadata"
            if self.accession.upper().startswith("GSM")
            else "fetch_sample_detailed_metadata"
        )
        if getattr(self._sq, name, None) is None:
            return None
        return self.detail

    @cached_property
    def experiments(self) -> StudyExperimentsResults:
        """Library preparations from the accession or its linked sequencing study."""
        detail = self._detail_or_none()
        exp = getattr(detail, "experiment", None) if detail is not None else None
        if exp is not None:
            items = exp if isinstance(exp, list) else [exp]
            return StudyExperimentsResults(items)
        study = self.sra
        if not study:
            return StudyExperimentsResults([])
        return self._sq.fetch_study_experiments(study)

    @cached_property
    def runs(self) -> StudyRunsResults:
        """Sequencing runs from this accession or its linked study."""
        if self.kind == "run":
            return StudyRunsResults([self._sq.fetch_run(self.accession)])
        detail = self._detail_or_none()
        runs = getattr(detail, "runs", None) if detail is not None else None
        if runs is not None:
            return StudyRunsResults(runs)
        study = self.sra
        if not study:
            return StudyRunsResults([])
        return self._sq.fetch_study_runs(study, full=True)

    @cached_property
    def sample_table(self) -> pd.DataFrame:
        """
        One row per sample: submitted, enriched and Pentimento fields together.

        Columns carry the prefix of their source (`submitted.`, `enriched.`,
        `pentimento.`), because the three reuse names such as tissue and sex.
        A source with no record of a sample leaves its columns empty.
        """
        return join_samples(self)

    @cached_property
    def fastqs(self) -> list[Any]:
        """One `RunFile` per FASTQ file of the runs: URL, name, size, md5."""
        return self.runs.files("fastq")

    @cached_property
    def supplementary(self) -> Any:
        """
        Processed files from the series/study and its samples.

        Series-scope files have sample=None. A GSM lists only its own files.
        GEO literal "NONE" entries are dropped because they have no URL.
        """
        from seqout.models.api_models import (  # noqa: PLC0415 - cycle
            SupplementaryFile,
            SupplementaryFiles,
        )

        def rows(raw: Any, sample: str | None) -> list:
            if not raw:
                return []
            entries = raw if isinstance(raw, (list, tuple)) else [raw]
            found = (SupplementaryFile.from_record(e, sample) for e in entries)
            return [f for f in found if f is not None]

        if self.kind == "sample":
            record = getattr(self.detail, "sample", None) or self.detail
            return SupplementaryFiles(
                rows(getattr(record, "supplementary_data", None), self.accession)
            )

        out = rows(getattr(self.meta, "supplementary_data", None), None)
        for sample in getattr(self.samples, "root", self.samples) or []:
            out.extend(
                rows(
                    getattr(sample, "supplementary_data", None),
                    getattr(sample, "accession", None),
                )
            )
        return SupplementaryFiles(out)

    @cached_property
    def bams(self) -> Any:
        """
        Submitted alignment files resolved through the SRA-side study.

        Missing linked studies or BAMs return an empty list.
        Experiment and run accessions narrow the result.
        """
        from seqout.models.api_models import BamFiles  # noqa: PLC0415 - cycle

        study = self.sra
        if not study:
            return BamFiles([])
        files = self._call("fetch_bams", study)

        # endpoint answers per study. Narrow when opened from a run or experiment
        if self.kind in ("run", "experiment"):
            want = self.accession.upper()
            mine = [
                b
                for b in files.root
                if want
                in {
                    (b.run_accession or "").upper(),
                    (b.experiment_accession or "").upper(),
                }
            ]
            return BamFiles(mine)
        return files

    @cached_property
    def similar(self) -> Any:
        """Studies closest to this dataset in embedding space."""
        return self._call("fetch_similar", self.project)

    @cached_property
    def single_cell(self) -> Any:
        """Per-sample Pentimento single-cell dimensions and read-derived calls."""
        return self._call("fetch_single_cell", self.project)

    @cached_property
    def links(self) -> ProjectCrossReferenceList:
        """Cross-references to the same data in other archives."""
        return self._call("fetch_cross_references", self.project)

    @cached_property
    def enriched(self) -> Any:
        """LLM-enriched per-sample metadata (tissue, disease, assay)."""
        return self._call("fetch_project_enriched_metadata", self.project)

    @cached_property
    def pubs(self) -> list[Publication]:
        """Publications linked to this project."""
        return self.meta.publications or []

    @cached_property
    def detail(self) -> Any:
        """
        The record for this exact accession: sample detail or run row.

        None for study or series accessions.
        """
        if self.kind in _ROOT_ENTITIES:
            return None
        if self.kind == "run":
            return self._sq.fetch_run(self.accession)
        if self.kind in ("sample", "experiment", "biosample"):
            name = (
                "fetch_geo_sample_detailed_metadata"
                if self.accession.upper().startswith("GSM")
                else "fetch_sample_detailed_metadata"
            )
            return self._call(name, self.accession)
        msg = (
            f"there is no detail record for {self.accession} "
            f"(a {self.kind}). Use .meta for the project it resolves to, "
            f"or .samples / .runs for its contents."
        )
        raise SeqoutError(msg)


class ShortNames:
    """One-word aliases over the fetch_* surface. Mixed into both clients."""

    def get(self, accession: str) -> Dataset:
        """Open any accession: series, study, experiment, sample or run."""
        return Dataset(self, accession)

    def paper(
        self,
        ident: str | int | None = None,
        *,
        pmid: str | int | None = None,
        doi: str | None = None,
    ) -> PublicationLookupResult:
        """Reverse lookup: the projects that back a publication."""
        return _call(self, "find_publication", ident, pmid=pmid, doi=doi)

    def author(self, name: str, limit: int = 200) -> AuthorProjectsResponse:
        """Every dataset linked to an author, across archives."""
        return _call(self, "search_author_projects", name, limit=limit)

    def classify(self, accession: str) -> AccessionClassification:
        """Report what kind of accession this is, and which archive owns it."""
        return _call(self, "classify_accession", accession)

    def sample_search(self, **kwargs: Any) -> Any:
        """Search samples across every study, on the harmonised data."""
        return _call(self, "sample_search", **kwargs)

    def single_cell(
        self,
        accession: str,
        limit: int | None = None,
        offset: int = 0,
        *,
        all_rows: bool = False,
    ) -> Any:
        """Per-sample matrix dimensions and read-derived calls for a study."""
        return _call(
            self,
            "fetch_single_cell",
            accession,
            limit=limit,
            offset=offset,
            all_rows=all_rows,
        )

    def microbes(self, accession: str, kind: str = "all", **kwargs: Any) -> Any:
        """Report the microbial sequence in one sample's reads, by organism."""
        return _call(self, "fetch_microbes", accession, kind=kind, **kwargs)

    def longread_summary(self) -> Any:
        """Corpus-wide totals for studies with a PacBio or Oxford Nanopore run."""
        return _call(self, "fetch_longread_summary")

    def longread_facets(self) -> Any:
        """Study counts per technology, platform, instrument, organism, archive."""
        return _call(self, "fetch_longread_facets")

    def longread_projects(self, **kwargs: Any) -> Any:
        """Studies with a PacBio or Oxford Nanopore experiment, any archive."""
        return _call(self, "fetch_longread_projects", **kwargs)

    def longread_chemistry(self, accession: str) -> Any:
        """Every PacBio/Oxford Nanopore run for a study."""
        return _call(self, "fetch_longread_chemistry", accession)

    def country_summary(self, code: str) -> Any:
        """Corpus-wide totals for studies submitted from one country."""
        return _call(self, "fetch_country_summary", code)

    def country_facets(self, code: str) -> Any:
        """Study counts per organism, assay, archive, year for one country."""
        return _call(self, "fetch_country_facets", code)

    def country_projects(self, code: str, **kwargs: Any) -> Any:
        """Studies submitted from one country."""
        return _call(self, "fetch_country_projects", code, **kwargs)

    def singlecell_summary(self) -> Any:
        """Corpus-wide totals for studies with single-cell evidence."""
        return _call(self, "fetch_singlecell_summary")

    def singlecell_facets(self) -> Any:
        """Study counts per chemistry, organism, tissue and modality."""
        return _call(self, "fetch_singlecell_facets")

    def singlecell_projects(self, **kwargs: Any) -> Any:
        """Studies with matrix or read-derived single-cell evidence."""
        return _call(self, "fetch_singlecell_projects", **kwargs)

    def perturbation_summary(self) -> Any:
        """Corpus-wide totals for single-cell studies with perturbation evidence."""
        return _call(self, "fetch_perturbation_summary")

    def perturbation_facets(self) -> Any:
        """Study counts per perturbation type, confidence, method, compound."""
        return _call(self, "fetch_perturbation_facets")

    def perturbation_projects(self, **kwargs: Any) -> Any:
        """Single-cell studies with genetic or chemical perturbation evidence."""
        return _call(self, "fetch_perturbation_projects", **kwargs)

    def spatial_summary(self) -> Any:
        """Corpus-wide totals for studies flagged spatial transcriptomics."""
        return _call(self, "fetch_spatial_summary")

    def spatial_facets(self) -> Any:
        """Study counts per platform, resolution, organism, tissue."""
        return _call(self, "fetch_spatial_facets")

    def spatial_projects(self, **kwargs: Any) -> Any:
        """Studies flagged single-cell modality Spatial Transcriptomics."""
        return _call(self, "fetch_spatial_projects", **kwargs)

    def disease_summary(self, collection: str) -> Any:
        """Corpus-wide totals for a disease collection or free-text MONDO term."""
        return _call(self, "fetch_disease_summary", collection)

    def disease_facets(self, collection: str) -> Any:
        """Study counts per facet for a disease collection or free-text term."""
        return _call(self, "fetch_disease_facets", collection)

    def disease_projects(self, collection: str, **kwargs: Any) -> Any:
        """Studies with a sample in a disease collection, or that match a MONDO term."""
        return _call(self, "fetch_disease_projects", collection, **kwargs)

    def disease_aliases(self, q: str, limit: int = 20) -> Any:
        """Resolve a GARD or NORD disease name to its MONDO ids."""
        return _call(self, "fetch_disease_aliases", q, limit=limit)

    def tissue_summary(self, term: str) -> Any:
        """Corpus-wide totals for a free-text UBERON tissue term."""
        return _call(self, "fetch_tissue_summary", term)

    def tissue_facets(self, term: str) -> Any:
        """Study counts per organism, assay, source, journal, country and year."""
        return _call(self, "fetch_tissue_facets", term)

    def tissue_projects(self, term: str, **kwargs: Any) -> Any:
        """Studies with a sample in a tissue that matches `term`."""
        return _call(self, "fetch_tissue_projects", term, **kwargs)

    def search_suggest(self, query: str) -> Any:
        """Suggest spelling corrections for a query. Empty when it needs none."""
        return _call(self, "fetch_search_suggest", query)

    def search_facets(self, query: str, **kwargs: Any) -> Any:
        """Count a search's full match set by facet, with `total` and `max_rank`."""
        return _call(self, "fetch_search_facets", query, **kwargs)

    def list_organisms(self, *, common_names: bool = False) -> Any:
        """Every organism recorded across archives."""
        return _call(self, "fetch_organisms", common_names=common_names)

    def list_library_strategies(self) -> Any:
        """Values `library_strategy` accepts, with record counts."""
        return _call(self, "fetch_library_strategies")

    def list_instrument_models(self) -> Any:
        """Values `instrument_model` accepts, with record counts."""
        return _call(self, "fetch_instrument_models")

    def list_platforms(self) -> Any:
        """Sequencing platforms, with record counts per archive."""
        return _call(self, "fetch_platforms")

    def list_centers(self, limit: int = 500) -> Any:
        """List submitting centres, most records first."""
        return _call(self, "fetch_centers", limit=limit)

    def list_journals(self, limit: int = 500) -> Any:
        """Values `journal` accepts, most records first."""
        return _call(self, "fetch_journals", limit=limit)

    def list_assays(self, country: str | None = None) -> Any:
        """Assay values at both levels, with study counts."""
        return _call(self, "fetch_assays", country=country)

    def single_cell_studies(self, **kwargs: Any) -> Any:
        """Studies with single-cell evidence, one row each."""
        return _call(self, "fetch_single_cell_studies", **kwargs)

    def single_cell_status(self, accession: str) -> Any:
        """Whether a study is single-cell, and the evidence behind the call."""
        return _call(self, "fetch_single_cell_status", accession)

    def single_cell_summary(self, accession: str) -> Any:
        """Study-level single-cell rollup: cells, reads scanned, microbes."""
        return _call(self, "fetch_single_cell_summary", accession)

    def citations(
        self,
        accession: str,
        type: str = "original",  # noqa: A002
    ) -> str:
        """BibTeX for the papers behind a dataset. Empty when there are none."""
        return _call(self, "fetch_citations", accession, type=type)

    def ontology(self, term: str, max_hops: int = 2, **kwargs: Any) -> Any:
        """Look a term up in the ontology graph. None when it is not there."""
        return _call(self, "fetch_ontology_term", term, max_hops, **kwargs)

    def summaries(self, accessions: list[str]) -> ProjectSummaryResultList:
        """Title / description / organisms for many projects in one request."""
        return _call(self, "bulk_fetch_project_summary", accessions)

    def similar(self, accession: str, limit: int = 10) -> Any:
        """Studies closest to `accession` in embedding space."""
        return _call(self, "fetch_similar", accession, limit=limit)

    def convert(self, accessions: Any, db: str | None = None) -> Any:
        """Resolve and cross-reference one or more accessions across archives."""
        return _call(self, "convert_accessions", accessions, db=db)

    def tissue_microbes(self, **kwargs: Any) -> Any:
        """Microbial detection rates per (cohort, tissue, organism) from Pentimento."""
        return _call(self, "fetch_tissue_microbes", **kwargs)

    def list_sample_values(self, column: str | None = None, limit: int = 50) -> Any:
        """List harmonised sample columns, or the top values for one column."""
        return _call(self, "fetch_sample_values", column=column, limit=limit)

    def last_updated(self, db: str | None = None) -> Any:
        """Latest indexed release timestamp per archive and backend version."""
        return _call(self, "fetch_last_updated", db=db)

    def search_investigators(self, query: str, **kwargs: Any) -> Any:
        """Rank investigators (PIs or all authors) behind a search query."""
        return _call(self, "fetch_search_investigators", query, **kwargs)
