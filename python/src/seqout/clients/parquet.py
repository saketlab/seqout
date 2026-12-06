import contextlib
import datetime
import json
import re
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, NoReturn, Self, get_args

import duckdb
import pandas as pd
from duckdb import DuckDBPyConnection

from seqout.constants import (
    DEFAULT_DOWNLOAD_CHUNK_SIZE,
    DEFAULT_MAX_WAIT,
    DEFAULT_NUM_RETRIES,
    DEFAULT_REQ_TIMEOUT,
    PARQUET_DUMP_BASE_URL,
)
from seqout.dataset import (
    _ARCHIVE_SAMPLE_PREFIXES,
    _EXP_PREFIXES,
    _RUN_PREFIXES,
    _STUDY_PREFIXES,
    ShortNames,
)
from seqout.exception import SeqoutError
from seqout.helpers import (
    _USER_AGENT,
    _download_file,
    download_all,
)
from seqout.models.api_models import (
    AuthorProjectsResponse,
    BamFiles,
    ExperimentSample,
    GeoSampleDetailedMetadata,
    InstituteFacet,
    LinkedProject,
    ProjectMetadataResult,
    PublicationLookupResult,
    SearchResult,
    StudyExperimentsResult,
    StudyExperimentsResults,
    StudyRunsResult,
    StudyRunsResults,
)
from seqout.models.models import BaseContainer
from seqout.models.parquet_models import (
    AeSample,
    EnaExperiment,
    GeoSample,
    SraExperiment,
    Study,
    _Channel,
)
from seqout.utils import (
    StudyRunDownloadMode,
    _md5_by_url,
    _run_files_to_fetch,
    _url_destinations,
    resolve_publication_id,
)


def _json_list(value: Any) -> list:
    """Read a list column that arrives as JSON text or as a list already."""
    return json.loads(value) if isinstance(value, str) and value else list(value or [])


# columns of run_download_links that map onto StudyRunsResult.
_RUN_COLS = (
    "run_accession, study_accession, experiment_accession, library_layout, "
    "fastq_ftp, fastq_bytes, fastq_md5, sra_ftp, sra_bytes, sra_md5, "
    "ncbi_sra_url, ncbi_sra_url_aws, ncbi_sra_normalized_url, "
    "ncbi_sra_normalized_bytes, ncbi_sra_lite_url, ncbi_sra_lite_bytes, "
    "ncbi_sra_lite_s3_url, ncbi_sra_lite_gs_url"
)

ParquetFile = Literal[
    "arrayexpress_experiments",
    "ena_studies",
    "geo_series",
    "sra_runs",
    "unified_centers",
    "arrayexpress_samples",
    "geo_contributors",
    "pubmed_metadata",
    "sra_samples",
    "unified_metadata",
    "ena_experiments",
    "geo_platforms",
    "run_download_links",
    "sra_studies",
    "ena_samples",
    "geo_samples",
    "sra_experiments",
    "sra_submissions",
    "gsa_studies",
    "gsa_experiments",
    "gsa_samples",
    "gsa_projects",
    "dra_studies",
    "dra_experiments",
    "dra_samples",
    "dra_runs",
    "dra_submissions",
    "gea_experiments",
    "gea_samples",
]

_ALL_PARQUET_FILES: list[ParquetFile] = list(get_args(ParquetFile))
_PARQUET_TABLE_RE = re.compile(
    r"(?<![A-Za-z0-9_/.])("
    + "|".join(sorted(_ALL_PARQUET_FILES, key=len, reverse=True))
    + r")(?![A-Za-z0-9_/.])"
)


def _rest_only(method: str, reason: str) -> NoReturn:
    """Raise because method requires the REST API."""
    msg = f"{method} reads the REST API; this client is Parquet. {reason}"
    raise SeqoutError(msg)


class _Datasource(StrEnum):
    Sra = "sra"
    Geo = "geo"
    Ena = "ena"
    Ae = "ae"
    Unknown = "unknown"


class SeqoutParquetClient(ShortNames):
    def __init__(
        self,
        base_url: str = PARQUET_DUMP_BASE_URL,
        timeout: int = DEFAULT_REQ_TIMEOUT,
        num_retries: int = DEFAULT_NUM_RETRIES,
        max_wait: int = DEFAULT_MAX_WAIT,
    ) -> None:
        self._base_url = base_url
        self._timeout = timeout
        self._num_retries = num_retries
        self._max_wait = max_wait
        self._source = base_url

        self._conn = duckdb.connect()
        self._setup_duckdb()

    def _setup_duckdb(self) -> None:
        try:
            self._conn.execute("LOAD httpfs;")
        except (duckdb.CatalogException, duckdb.IOException):
            # IOException: httpfs missing. CatalogException: extension unknown.
            self._conn.execute("INSTALL httpfs; LOAD httpfs;")
        self._conn.execute("SET enable_http_metadata_cache=true;")
        # Appended to DuckDB's User-Agent so seqout.org can attribute parquet reads.
        with contextlib.suppress(duckdb.Error):
            self._conn.execute(
                f"SET custom_user_agent='{_USER_AGENT.replace(chr(39), '')}';"
            )
        self._conn.execute("SET enable_object_cache=true;")
        with contextlib.suppress(duckdb.InvalidInputException):
            self._conn.execute("SET enable_progress_bar=false;")

    def set_source(self, source_dir: Path | str) -> None:
        """Point the backend at a Parquet dump: a URL or a local directory."""
        self._source = source_dir

    def download_parquet_files(
        self,
        output_dir: Path | str,
        files: list[ParquetFile] = _ALL_PARQUET_FILES,
        num_workers: int | None = None,
        chunk_size: int = DEFAULT_DOWNLOAD_CHUNK_SIZE,
        *,
        with_pbar: bool = False,
    ) -> None:
        """
        Download Parquet files from the configured source into output_dir.

        Args:
            output_dir: Created if it does not exist.
            files: Which tables to fetch. Defaults to every table.
            num_workers: Parallel downloads. Defaults to the core count less two,
                at most 8: the archives throttle on connection count.
            chunk_size: Bytes per read from the socket.
            with_pbar: Show overall download progress. False suppresses it.

        """
        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)
        # a local source has nothing to download
        source = str(self._source).rstrip("/")
        if not source.startswith(("http://", "https://")):
            source = self._base_url
        url_to_dest = {f"{source}/{f}.parquet": out / f"{f}.parquet" for f in files}
        self._download_many(url_to_dest, num_workers, chunk_size, with_pbar=with_pbar)

    def _datasource_from_study_accession(self, study_accession: str) -> _Datasource:
        if study_accession.startswith(("SRP", "ERP", "DRP")):
            return _Datasource.Sra
        if study_accession.startswith("GSE"):
            return _Datasource.Geo
        if study_accession.startswith("PRJ"):
            return _Datasource.Ena
        if study_accession.startswith("E-"):
            return _Datasource.Ae
        return _Datasource.Unknown

    def execute_query(
        self, query: str, params: list | None = None
    ) -> DuckDBPyConnection:
        """
        Replace table names with Parquet scans, then run the SQL through DuckDB.

        Textual replacement also catches column aliases, so choose aliases distinct
        from table names.

        Args:
            query: The SQL to run.
            params: Values for the query's placeholders.

        """
        query = _PARQUET_TABLE_RE.sub(
            lambda m: f'read_parquet("{self._source}/{m.group(1)}.parquet")',
            query,
        )

        return self._conn.execute(query, params or [])

    def fetch_study(self, accession: str) -> Study:
        """Fetch one study from the unified metadata table."""
        result = self.execute_query(
            "SELECT canonical_accession, source, title, description, aliases, "
            "organism_counts, library_strategy_counts, assay_l1_counts, "
            "assay_l2_counts, n_experiments, n_samples, center_names, pmid, "
            "journal, citation_count, first_published, is_single_cell, "
            "single_cell_modality FROM unified_metadata WHERE canonical_accession = ?",
            [accession],
        ).fetchone()
        if not result:
            raise SeqoutError(f"failed to fetch {accession} study")

        def _flatten_json_str_keys(json_str: str | None) -> list:
            if not json_str:
                return []
            return list(dict(json.loads(json_str)).keys())

        (
            accession,
            source,
            title,
            description,
            aliases,
            organisms,
            library_strategies,
            assay_l1,
            assay_l2,
            num_experiments,
            num_samples,
            center_names,
            pubmed_id,
            journal,
            citation_count,
            published_at,
            is_single_cell,
            single_cell_modality,
        ) = result

        overall_design: str | None = None

        if source == "geo":
            result = self.execute_query(
                "SELECT overall_design FROM geo_series WHERE accession = ?", [accession]
            ).fetchone()
            if result:
                (overall_design,) = result

        parsed_aliases = (
            list(dict(json.loads(aliases)).values())
            if isinstance(aliases, str) and aliases
            else list(aliases or [])
        )
        parsed_centers = _json_list(center_names)
        parsed_date = (
            datetime.date.fromisoformat(str(published_at)[:10])
            if published_at
            else None
        )
        return Study(
            accession=accession,
            title=title,
            description=description,
            overall_design=overall_design,
            aliases=parsed_aliases,
            organisms=_flatten_json_str_keys(organisms),
            library_strategies=_flatten_json_str_keys(library_strategies),
            assay_l1=_flatten_json_str_keys(assay_l1),
            assay_l2=_flatten_json_str_keys(assay_l2),
            num_experiments=int(num_experiments or 0),
            num_samples=int(num_samples or 0),
            center_names=parsed_centers,
            pubmed_id=pubmed_id,
            journal=journal,
            citation_count=int(citation_count or 0),
            published_at=parsed_date,
            is_single_cell=bool(is_single_cell),
            single_cell_modality=single_cell_modality,
        )

    def _fetch_experiments_helper(
        self, study_accession: str, datasource: Literal["sra", "ena"]
    ) -> BaseContainer[SraExperiment] | BaseContainer[EnaExperiment]:
        if datasource == "sra":
            rel = self.execute_query(
                "SELECT accession, design_description, library_layout, "
                "library_name, library_selection, library_source, "
                "library_strategy, samples, platform, instrument_model, "
                "title, submission FROM sra_experiments WHERE study = ?",
                [study_accession],
            )

            cols = [desc[0] for desc in rel.description]
            experiments: list[SraExperiment] = []

            for r in rel.fetchall():
                d = dict(zip(cols, r, strict=False))
                d["samples"] = _json_list(d["samples"])
                experiments.append(SraExperiment.model_validate(d))
            return BaseContainer(experiments)

        rel = self.execute_query(
            "SELECT experiment_accession AS accession, experiment_title AS title, "
            "instrument_platform AS platform, instrument_model, library_layout, "
            "library_name, library_selection, library_source, library_strategy, "
            "sample_accession AS sample, scientific_name AS organism, "
            "tax_id AS taxonomy_id, host, tissue_type, cell_type, "
            "disease, dev_stage, base_count, read_count "
            "FROM ena_experiments WHERE study_accession = ?",
            [study_accession],
        )

        cols = [desc[0] for desc in rel.description if desc[0]]
        experiments: list[EnaExperiment] = []

        for r in rel.fetchall():
            d = dict(zip(cols, r, strict=False))
            experiments.append(EnaExperiment.model_validate(d))
        return BaseContainer(experiments)

    def fetch_experiments(
        self, study_accession: str
    ) -> BaseContainer[SraExperiment] | BaseContainer[EnaExperiment]:
        """
        Fetch the experiments of an SRA or ENA study.

        Raises:
            SeqoutError: If the accession belongs to another source.

        """
        datasource = self._datasource_from_study_accession(study_accession)
        if datasource not in (datasource.Sra, datasource.Ena):
            raise SeqoutError(
                "experiments can be only fetched for accessions related to"
                f" SRA or ENA. {study_accession} is from {datasource}"
            )

        datasource_str = "sra" if datasource == datasource.Sra else "ena"
        return self._fetch_experiments_helper(study_accession, datasource_str)

    def _fetch_samples_helper(
        self, study_accession: str, datasource: Literal["geo", "ae"]
    ) -> BaseContainer[GeoSample] | BaseContainer[AeSample]:
        if datasource == "geo":
            result = self.execute_query(
                "SELECT samples_ref FROM geo_series WHERE accession = ?",
                [study_accession],
            ).fetchone()
            if not result:
                raise SeqoutError(
                    f"failed to fetch samples for {study_accession} study"
                )

            # samples_ref can be a plain GSM list or a list of @ref objects.
            samples = [
                str(v["@ref"] if isinstance(v, dict) else v)
                for v in json.loads(result[0] or "[]")
            ]
            if not samples:
                return BaseContainer([])
            placeholders = ", ".join(["?"] * len(samples))

            rel = self.execute_query(
                "SELECT accession, channel_count, channels AS channels_json, "  # noqa: S608
                "title, description, platform_ref AS platform, "
                "supplementary_data AS supplementary_data_json, "
                "hybridization_protocol, scan_protocol FROM geo_samples "
                f"WHERE accession IN ({placeholders})",
                samples,
            )

            cols = [desc[0] for desc in rel.description if desc[0]]
            geo_samples: list[GeoSample] = []

            def _first_organism(ch: dict) -> dict:
                # a channel with more than one species arrives as a list.
                org = ch.get("Organism")
                if isinstance(org, list):
                    org = org[0] if org else None
                return dict(org) if org else {}

            for r in rel.fetchall():
                d = dict(zip(cols, r, strict=False))
                channels: list[dict] = json.loads(d["channels_json"] or "[]")
                d["channels"] = [
                    _Channel(
                        position=ch["@position"],
                        characteristics=ch["Characteristics"],
                        molecule=ch["Molecule"],
                        organism=_first_organism(ch).get("#text"),
                        taxonomy_id=_first_organism(ch).get("@taxid"),
                        source=ch["Source"],
                        extract_protocol=ch.get("Extract-Protocol"),
                        growth_protocol=ch.get("Growth-Protocol"),
                        treatment_protocol=ch.get("Treatment-Protocol"),
                    )
                    for ch in channels
                ]
                d["supplementary_data"] = [
                    str(v["#text"]).replace("ftp://", "https://", 1)
                    for v in json.loads(d["supplementary_data_json"] or "[]")
                    if v["@type"] != "unknown"
                ]
                geo_samples.append(GeoSample.model_validate(d))

            return BaseContainer(geo_samples)
        # DDBJ GEA shares the E- prefix and keeps its samples in its own table
        gea = study_accession.upper().startswith("E-GEAD-")
        table = "gea_samples" if gea else "arrayexpress_samples"
        rows = self._query_rows(
            "SELECT source_name, sample_title AS title, "  # noqa: S608
            "sample_description AS description, organism, organism_part, "
            "cell_type, genotype, library_strategy, library_source, "
            "library_selection, attributes_json "
            f"FROM {table} WHERE experiment_accession = ?",
            [study_accession],
        )
        ae_samples: list[AeSample] = []
        for d in rows:
            raw_attrs = d.pop("attributes_json", None)
            attrs = (
                json.loads(raw_attrs)
                if isinstance(raw_attrs, str) and raw_attrs
                else {}
            )
            ae_samples.append(
                AeSample.model_validate(
                    {
                        **d,
                        "accession": d.get("source_name") or "",
                        "source_name": d.get("source_name") or "",
                        "supplementary_data": [],
                        "attributes": attrs if isinstance(attrs, dict) else {},
                    }
                )
            )
        return BaseContainer(ae_samples)

    def fetch_samples(
        self, study_accession: str
    ) -> BaseContainer[GeoSample] | BaseContainer[AeSample]:
        """
        Fetch the samples of a GEO series or ArrayExpress experiment.

        Raises:
            SeqoutError: If the accession belongs to another source.

        """
        datasource = self._datasource_from_study_accession(study_accession)
        if datasource not in (datasource.Geo, datasource.Ae):
            raise SeqoutError(
                "samples can be only fetched for accessions related to"
                f" GEO or AE. {study_accession} is from {datasource}"
            )

        datasource_str = "geo" if datasource == datasource.Geo else "ae"
        return self._fetch_samples_helper(study_accession, datasource_str)

    # Method names and models match SeqoutAPIClient for backend-neutral CLI paths.

    def _query_rows(self, sql: str, params: list | None = None) -> list[dict]:
        rel = self.execute_query(sql, params)
        cols = [d[0] for d in rel.description]
        return [dict(zip(cols, r, strict=False)) for r in rel.fetchall()]

    def _row_to_run(self, d: dict) -> StudyRunsResult:
        nb = d.get("ncbi_sra_normalized_bytes")
        d["ncbi_sra_normalized_bytes"] = int(nb) if nb not in (None, "") else None
        return StudyRunsResult.model_validate(d)

    def fetch_study_runs(
        self, study_id: str, *, full: bool = False
    ) -> StudyRunsResults:
        """
        Fetch the sequencing runs of a study, with their file URLs.

        Args:
            study_id: A study accession.
            full: Accepted for parity with the API client. Parquet always reads
                every run.

        """
        _ = full
        rows = self._query_rows(
            f"SELECT {_RUN_COLS} FROM run_download_links WHERE study_accession = ?",  # noqa: S608
            [study_id],
        )
        return StudyRunsResults([self._row_to_run(r) for r in rows])

    def fetch_run(self, run_id: str) -> StudyRunsResult:
        """
        Fetch one run.

        Raises:
            SeqoutError: If the run is absent from the dump.

        """
        rows = self._query_rows(
            f"SELECT {_RUN_COLS} FROM run_download_links "  # noqa: S608
            "WHERE run_accession = ? LIMIT 1",
            [run_id],
        )
        if not rows:
            raise SeqoutError(f"run {run_id} not found in the parquet dump")
        return self._row_to_run(rows[0])

    def fetch_study_experiments(self, study_id: str) -> StudyExperimentsResults:
        """Fetch the library preparations of a study."""
        up = study_id.upper()
        if up.startswith(("ERP", "PRJ")):
            rows = self._query_rows(
                "SELECT DISTINCT experiment_accession AS accession, "
                "experiment_title AS title, library_layout, library_name, "
                "library_selection, library_source, library_strategy, "
                "sample_accession, instrument_platform AS platform, "
                "instrument_model "
                "FROM ena_experiments WHERE study_accession = ?",
                [study_id],
            )
            exps = [
                StudyExperimentsResult.model_validate(
                    {
                        **d,
                        "samples": [d["sample_accession"]]
                        if d.get("sample_accession")
                        else [],
                    }
                )
                for d in rows
            ]
            if exps:
                return StudyExperimentsResults(exps)

        def by_study(table: str) -> list[StudyExperimentsResult]:
            found = self._query_rows(
                "SELECT accession, title, design_description, library_layout, "  # noqa: S608
                "library_name, library_selection, library_source, library_strategy, "
                "samples, platform, instrument_model, submission "
                f"FROM {table} WHERE study = ?",
                [study_id],
            )
            parsed = []
            for d in found:
                d["samples"] = _json_list(d.get("samples"))
                parsed.append(StudyExperimentsResult.model_validate(d))
            return parsed

        # a dump without the table raises IOException. A bad query must surface
        if up.startswith("DRP"):
            with contextlib.suppress(duckdb.IOException):
                exps = by_study("dra_experiments")
                if exps:
                    return StudyExperimentsResults(exps)
        if up.startswith(("CRA", "HRA")):
            with contextlib.suppress(duckdb.IOException):
                rows = self._query_rows(
                    "SELECT accession, title, library_layout, library_name, "
                    "library_selection, library_source, library_strategy, "
                    "platform, instrument_model "
                    "FROM gsa_experiments WHERE study_accession = ?",
                    [study_id],
                )
                if rows:
                    return StudyExperimentsResults(
                        [StudyExperimentsResult.model_validate(d) for d in rows]
                    )

        return StudyExperimentsResults(by_study("sra_experiments"))

    def find_publication(
        self,
        ident: str | int | None = None,
        *,
        pmid: str | int | None = None,
        doi: str | None = None,
    ) -> PublicationLookupResult:
        """Look a publication up by PubMed ID or DOI and list the projects it names."""
        pmid, doi = resolve_publication_id(ident, pmid=pmid, doi=doi)
        if doi and not pmid:
            rows = self._query_rows(
                "SELECT pmid, title, journal, doi FROM pubmed_metadata "
                "WHERE doi = ? LIMIT 1",
                [doi],
            )
        else:
            rows = self._query_rows(
                "SELECT pmid, title, journal, doi FROM pubmed_metadata "
                "WHERE pmid = ? LIMIT 1",
                [pmid],
            )
        pub = rows[0] if rows else {}
        resolved_pmid = pub.get("pmid") or pmid
        projects: list[LinkedProject] = []
        if resolved_pmid:
            prows = self._query_rows(
                "SELECT canonical_accession, source, title FROM unified_metadata "
                "WHERE pmid = ?",
                [str(resolved_pmid)],
            )
            projects = [
                LinkedProject(
                    accession=r["canonical_accession"],
                    source=r.get("source"),
                    title=r.get("title"),
                )
                for r in prows
            ]
        return PublicationLookupResult(
            pmid=resolved_pmid,
            doi=pub.get("doi") or doi,
            title=pub.get("title"),
            journal=pub.get("journal"),
            projects=projects,
            total_projects=len(projects),
        )

    def search_author_projects(
        self, name: str, limit: int = 200
    ) -> AuthorProjectsResponse:
        """
        List GEO datasets whose contributor names contain the given name.

        Parquet has GEO contributors only. API searches publication authors
        across sources.

        Args:
            name: Substring to match against contributor names.
            limit: Maximum datasets to return.

        """
        rows = self._query_rows(
            "SELECT c.accession AS accession, u.title AS title, "
            "u.dominant_scientific_name AS organism, "
            "c.organization AS organization "
            "FROM geo_contributors c "
            "LEFT JOIN unified_metadata u ON u.canonical_accession = c.accession "
            "WHERE c.person ILIKE '%' || ? || '%' LIMIT ?",
            [name, limit],
        )
        seen: set[str] = set()
        results: list[SearchResult] = []
        inst: dict[str, int] = {}
        for r in rows:
            org = r.get("organization")
            if org:
                inst[org] = inst.get(org, 0) + 1
            acc = r["accession"]
            if acc in seen:
                continue
            seen.add(acc)
            results.append(
                SearchResult(
                    accession=acc,
                    title=r.get("title") or acc,
                    source="geo",
                    organisms=[r["organism"]] if r.get("organism") else [],
                )
            )
        institutes = [
            InstituteFacet(name=k, count=v)
            for k, v in sorted(inst.items(), key=lambda kv: -kv[1])
        ]
        return AuthorProjectsResponse(
            q=name, total=len(results), results=results, institutes=institutes
        )

    def fetch_project_metadata(self, accession: str) -> ProjectMetadataResult:
        """
        Fetch the project record from the unified metadata table.

        Raises:
            SeqoutError: If the project is absent from the dump.

        """
        rows = self._query_rows(
            "SELECT canonical_accession, source, title, description, "
            "organism_counts, pmid, journal, citation_count "
            "FROM unified_metadata WHERE canonical_accession = ?",
            [accession],
        )
        if not rows:
            raise SeqoutError(f"project {accession} not found in the parquet dump")
        r = rows[0]
        organisms = (
            list(json.loads(r["organism_counts"]).keys())
            if r.get("organism_counts")
            else []
        )
        pmid = r.get("pmid")
        doi = None
        if pmid:
            drows = self._query_rows(
                "SELECT doi FROM pubmed_metadata WHERE pmid = ? LIMIT 1", [str(pmid)]
            )
            doi = drows[0].get("doi") if drows else None
        supp: list = []
        if r.get("source") == "geo":
            srows = self._query_rows(
                "SELECT supplementary_data FROM geo_series WHERE accession = ? LIMIT 1",
                [accession],
            )
            if srows and srows[0].get("supplementary_data"):
                supp = json.loads(srows[0]["supplementary_data"])
        pubs = (
            [{"pmid": str(pmid), "doi": doi, "journal": r.get("journal")}]
            if pmid
            else []
        )
        return ProjectMetadataResult.model_validate(
            {
                "accession": accession,
                "title": r.get("title") or accession,
                "summary": r.get("description"),
                "organisms": organisms,
                "pmid": str(pmid) if pmid else None,
                "doi": doi,
                "journal": r.get("journal"),
                "citation_count": r.get("citation_count") or 0,
                "supplementary_data": supp,
                "publications": pubs,
            }
        )

    def fetch_geo_sample_detailed_metadata(
        self, sample_id: str
    ) -> GeoSampleDetailedMetadata:
        """
        Fetch one GSM, including the supplementary files it carries.

        Raises:
            SeqoutError: If the sample is absent from the dump.

        """
        rows = self._query_rows(
            "SELECT accession, title, description, sample_type, channel_count, "
            "channels, platform_ref, supplementary_data, hybridization_protocol, "
            "scan_protocol, published_at, updated_at "
            "FROM geo_samples WHERE accession = ?",
            [sample_id],
        )
        if not rows:
            raise SeqoutError(f"sample {sample_id} not found in the parquet dump")
        row = dict(rows[0])
        for key in ("channels", "supplementary_data"):
            if isinstance(row.get(key), str):
                row[key] = json.loads(row[key])
        series = self.gsm_series(sample_id)
        return GeoSampleDetailedMetadata(
            sample_type=row.get("sample_type") or "",
            project=self.fetch_project_metadata(series)
            if series
            else ProjectMetadataResult(accession=sample_id, title=sample_id),
            sample=ExperimentSample.model_validate(row),
        )

    def resolve_study(self, accession: str) -> str | None:
        """Resolve a child accession (run/experiment/sample) to its study root."""
        up = accession.upper()
        if up.startswith(_STUDY_PREFIXES):
            return accession
        if up.startswith(_RUN_PREFIXES):
            rows = self._query_rows(
                "SELECT study_accession FROM run_download_links "
                "WHERE run_accession = ? LIMIT 1",
                [accession],
            )
            return rows[0].get("study_accession") if rows else None
        if up.startswith(_EXP_PREFIXES):
            rows = self._query_rows(
                "SELECT study FROM sra_experiments WHERE accession = ? LIMIT 1",
                [accession],
            )
            return rows[0].get("study") if rows else None
        if up.startswith(_ARCHIVE_SAMPLE_PREFIXES):
            rows = self._query_rows(
                "SELECT study, samples FROM sra_experiments "
                "WHERE samples LIKE '%' || ? || '%'",
                [accession],
            )
            for row in rows:
                raw = row.get("samples")
                if raw == accession:
                    return row.get("study")
                try:
                    items = _json_list(raw)
                except json.JSONDecodeError:
                    items = [s.strip() for s in str(raw or "").split(",")]
                if accession in items:
                    return row.get("study")
        return None

    def linked_study(self, accession: str) -> str | None:
        """Return a GEO/AE series' linked SRA (preferred) or ENA study, via aliases."""
        rows = self._query_rows(
            "SELECT aliases FROM unified_metadata "
            "WHERE canonical_accession = ? LIMIT 1",
            [accession],
        )
        if not rows or not rows[0].get("aliases"):
            return None
        aliases = json.loads(rows[0]["aliases"])
        return aliases.get("sra") or aliases.get("ena") or None

    def linked_geo(self, accession: str) -> str | None:
        """Return the GEO series whose aliases point back at an SRA/ENA study."""
        rows = self._query_rows(
            "SELECT canonical_accession, aliases FROM unified_metadata "
            "WHERE source = 'geo' AND aliases LIKE '%' || ? || '%'",
            [accession],
        )
        for row in rows:
            raw = row.get("aliases")
            if not raw:
                continue
            parsed = json.loads(raw) if isinstance(raw, str) else raw
            vals = parsed.values() if isinstance(parsed, dict) else parsed
            for v in vals or ():
                if v == accession or (isinstance(v, list) and accession in v):
                    return row.get("canonical_accession")
        return None

    def gsm_series(self, gsm: str) -> str | None:
        """Return the GEO series (GSE) a GEO sample (GSM) belongs to."""
        rows = self._query_rows(
            "SELECT accession, samples_ref FROM geo_series "
            "WHERE samples_ref LIKE '%' || ? || '%'",
            [gsm],
        )
        for row in rows:
            raw = row.get("samples_ref")
            if not raw:
                continue
            items = json.loads(raw) if isinstance(raw, str) else raw
            refs = [str(v["@ref"] if isinstance(v, dict) else v) for v in (items or [])]
            if gsm in refs:
                return row.get("accession")
        return None

    # downloader has no API-client dependency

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
            _download_file(
                url=url,
                dest_path=dest_path,
                chunk_size=chunk_size,
                num_retries=self._num_retries,
                timeout=self._timeout,
                max_wait=self._max_wait,
                with_pbar=with_pbar,
            )

        download_all(
            url_to_dest, fetch, num_workers=num_workers, with_pbar=with_pbar, md5s=md5s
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

    def tables(self) -> pd.DataFrame:
        """
        List the dump's tables and any tables made in this DuckDB session.

        `registered` is False for a dump table, which is read from Parquet on
        each query rather than held in DuckDB.
        """
        live = self._conn.execute(
            "SELECT table_name, table_type FROM information_schema.tables "
            "WHERE table_schema = 'main'"
        ).df()
        live["registered"] = True
        made = set(live["table_name"])
        remote = pd.DataFrame(
            {
                "table_name": [t for t in _ALL_PARQUET_FILES if t not in made],
                "table_type": "VIEW",
                "registered": False,
            }
        )
        out = pd.concat([live, remote], ignore_index=True)
        return out.sort_values(["table_type", "table_name"], ignore_index=True)

    def fetch_bams(self, accession: str) -> BamFiles:  # noqa: ARG002
        """
        Raise because complete alignment metadata lives behind the REST API.

        `run_download_links` lacks the ArrayExpress side, so a Parquet
        answer is partial.
        """
        _rest_only("fetch_bams", "Open an API client for it: connect().get(...).bams")

    def fetch_citations(
        self,
        accession: str,  # noqa: ARG002 - the signature it stands in for
        type: Literal["original", "all"] = "original",  # noqa: A002, ARG002
    ) -> str:
        """
        Raise because complete BibTeX rendering lives behind the REST API.

        The dump lacks reanalysis-paper records, so a Parquet answer is partial.
        """
        _rest_only("citations", "Open an API client for it: connect().citations(...)")

    def download_project_supplementary_data(
        self,
        metadata: ProjectMetadataResult,
        out_dir: Path | str,
        *,
        num_workers: int | None = None,
        chunk_size: int = DEFAULT_DOWNLOAD_CHUNK_SIZE,
        with_pbar: bool = True,
    ) -> None:
        """Download a project's supplementary files into out_dir."""
        self.download_files(
            [url for url, _ in metadata.supplementary_data],
            Path(out_dir),
            num_workers=num_workers,
            chunk_size=chunk_size,
            with_pbar=with_pbar,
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
        """Release client resources and close the DuckDB connection."""
        with contextlib.suppress(Exception):
            self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def _collection(name: str) -> tuple[str, ...]:
    return tuple(f"fetch_{name}_{part}" for part in ("summary", "facets", "projects"))


# REST-only methods, keyed by the message to raise
_REST_ONLY_BY_REASON: dict[str, tuple[str, ...]] = {
    "The harmonised sample table is not in the dump.": (
        "sample_search",
        "fetch_project_enriched_metadata",
        "fetch_sample_values",
    ),
    "The parser that reads the sentence runs on the server.": ("search_nl",),
    "There is no supplementary-file scan table in the dump.": (
        "fetch_supplementary_files",
    ),
    "There is no Pentimento table in the dump.": (
        "fetch_single_cell",
        "fetch_microbes",
        "fetch_single_cell_studies",
        "fetch_single_cell_status",
        "fetch_single_cell_summary",
        "fetch_tissue_microbes",
    ),
    "There is no long-read collection table in the dump.": _collection("longread"),
    "There is no long-read chemistry table in the dump.": ("fetch_longread_chemistry",),
    "There is no country collection table in the dump.": _collection("country"),
    "There is no single-cell collection table in the dump.": _collection("singlecell"),
    "There is no perturbation collection table in the dump.": _collection(
        "perturbation"
    ),
    "There is no spatial collection table in the dump.": _collection("spatial"),
    "There is no disease collection table in the dump.": _collection("disease"),
    "There is no disease alias table in the dump.": ("fetch_disease_aliases",),
    "There is no tissue collection table in the dump.": _collection("tissue"),
    "The search index is not in the dump; use execute_query() for SQL over it.": (
        "search",
        "bulk_search",
        "fetch_search_suggest",
        "fetch_search_investigators",
    ),
    "The search index is not in the dump; group with execute_query instead.": (
        "fetch_search_facets",
    ),
    "Count values with execute_query instead.": (
        "fetch_organisms",
        "fetch_library_strategies",
        "fetch_instrument_models",
        "fetch_platforms",
        "fetch_centers",
        "fetch_journals",
        "fetch_assays",
    ),
    "The ontology graph is a separate database and is not in the dump.": (
        "fetch_ontology_term",
        "search_ontology",
        "match_ontology",
        "ontology_descendants",
        "map_to_ontology",
    ),
    "Precomputed embedding neighbours are not in the dump.": ("fetch_similar",),
    "Batch cross-archive conversion runs on the server.": (
        "convert_accessions",
        "classify_accession",
        "fetch_cross_references",
    ),
    "Use execute_query() over unified_metadata for summaries or metadata.": (
        "fetch_project_summary",
        "bulk_fetch_project_summary",
        "fetch_experiment_runs",
        "fetch_sample_metadata",
        "fetch_sample_detailed_metadata",
    ),
    "Index freshness metadata is served by the REST API.": ("fetch_last_updated",),
    "Open an API client for it: connect().download_bams(...).": ("download_bams",),
}
_REST_ONLY = {m: why for why, methods in _REST_ONLY_BY_REASON.items() for m in methods}


def _rest_only_stub(method: str, reason: str) -> Callable[..., NoReturn]:
    def stub(self: SeqoutParquetClient, *args: Any, **kwargs: Any) -> NoReturn:  # noqa: ARG001
        _rest_only(method, reason)

    stub.__name__ = stub.__qualname__ = method
    stub.__doc__ = f"Raise: {method} reads the REST API. {reason}"
    return stub


for _name, _reason in _REST_ONLY.items():
    setattr(SeqoutParquetClient, _name, _rest_only_stub(_name, _reason))
