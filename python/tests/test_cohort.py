"""Harmonised cohort filters, paging and attributes."""

from __future__ import annotations

import pytest

from seqout.clients.api import SeqoutAPIClient
from seqout.cohort import COHORT_FILTERS, check_filters, is_single_cell
from seqout.models.cohort_models import (
    Cohort,
    CohortSample,
    MicrobeOrganism,
    Microbes,
    SingleCellSample,
    SingleCellSamples,
)


class TestFilters:
    def test_an_unknown_filter_is_refused(self):
        with pytest.raises(ValueError, match="unknown sample filter"):
            check_filters({"not_a_filter": 1})

    def test_a_near_miss_is_suggested(self):
        with pytest.raises(ValueError, match=r"Did you mean.*tissue"):
            check_filters({"tisue": "liver"})

    def test_the_vocabulary_covers_each_group(self):
        for name in (
            "tissue",  # substring
            "organism",  # exact
            "disease_ontology_id",  # ontology CURIE
            "age_min_years",
            "min_cell_count",  # range
            "microbe",
            "hpv_type",  # read-derived
        ):
            assert name in COHORT_FILTERS


class TestSingleCellAssay:
    def test_sc_inside_a_word_is_not_a_single_cell_assay(self):
        bulk = CohortSample(
            assay="RNA-Seq",
            assay_ontology_name="transcription profiling by high throughput sequencing",
        )
        assert not is_single_cell(bulk, "assay")
        assert is_single_cell(CohortSample(assay="snATAC-seq"), "assay")


class TestSampleSearch:
    @pytest.fixture(autouse=True)
    def _pages(self, mock_paginated_client):
        self._client = mock_paginated_client

    def test_a_filter_is_required(self):
        with pytest.raises(ValueError, match="at least one filter"):
            SeqoutAPIClient().sample_search()

    def test_an_unsortable_field_is_refused(self):
        with pytest.raises(ValueError, match="sort must be"):
            SeqoutAPIClient().sample_search(tissue="liver", sort="nonsense")

    def test_the_total_and_filters_ride_beside_the_rows(self):
        sq, _ = self._client(
            [
                {
                    "samples": [{"sample": "S1"}],
                    "total": 476,
                    "filters": {"tissue": "liver"},
                }
            ]
        )
        out = sq.sample_search(tissue="liver")
        assert out.total == 476
        assert out.filters == {"tissue": "liver"}

    def test_it_follows_next_offset_to_the_end(self):
        sq, seen = self._client(
            [
                {"samples": [{"sample": "S1"}], "total": 2, "next_offset": 1},
                {"samples": [{"sample": "S2"}], "total": 2, "next_offset": None},
            ]
        )
        out = sq.sample_search(tissue="liver")
        assert [s.sample for s in out] == ["S1", "S2"]
        assert seen[1]["offset"] == 1

    def test_a_page_with_no_rows_stops_the_walk(self):
        # A stale next_offset otherwise pages forever.
        sq, seen = self._client([{"samples": [], "total": 9, "next_offset": 500}])
        assert len(sq.sample_search(tissue="liver")) == 0
        assert len(seen) == 1

    def test_limit_cuts_the_result_and_the_request(self):
        sq, seen = self._client(
            [{"samples": [{"sample": f"S{i}"} for i in range(5)], "total": 99}]
        )
        out = sq.sample_search(tissue="liver", limit=3)
        assert len(out) == 3
        assert seen[0]["limit"] == 3

    def test_the_microbe_tier_filters_are_forwarded(self):
        sq, seen = self._client([{"samples": [], "total": 0}])
        sq.sample_search(
            microbe="HSV1", microbe_tier="any", microbe_exclude_background=True
        )
        assert seen[0]["microbe_tier"] == "any"
        assert seen[0]["microbe_exclude_background"] == "true"

    def test_single_cell_reads_full_pages_until_limit_rows_match(self):
        sq, seen = self._client(
            [
                {
                    "samples": [
                        {"sample": "B1", "assay": "RNA-Seq"},
                        {"sample": "S1", "assay": "scRNA-Seq"},
                    ],
                    "total": 4,
                    "next_offset": 2,
                },
                {
                    "samples": [
                        {"sample": "S2", "assay": "10x 3' v3"},
                        {"sample": "S3", "assay_is_single_cell": True},
                    ],
                    "total": 4,
                },
            ]
        )
        out = sq.sample_search(tissue="lung", single_cell="either", limit=2)
        assert [s.sample for s in out] == ["S1", "S2"]
        assert out.total == 4
        # the first page's hit rate sizes the second page
        assert [p["limit"] for p in seen] == [8, 3]

    def test_the_flag_route_filters_on_the_server_and_warns(self, caplog):
        sq, seen = self._client([{"samples": [], "total": 0}])
        with caplog.at_level("WARNING"):
            sq.sample_search(tissue="liver", single_cell="flag")
        assert seen[0]["single_cell_only"] == "true"
        assert "assay_is_single_cell" in caplog.text

    def test_the_two_ways_of_asking_cannot_be_combined(self):
        with pytest.raises(ValueError, match="not both"):
            SeqoutAPIClient().sample_search(
                tissue="liver", single_cell="assay", single_cell_only=True
            )

    def test_an_unknown_single_cell_route_is_refused(self):
        with pytest.raises(ValueError, match="single_cell must be"):
            SeqoutAPIClient().sample_search(tissue="liver", single_cell="assays")

    def test_descendants_are_expanded_unless_told_otherwise(self):
        sq, seen = self._client([{"samples": [], "total": 0}])
        sq.sample_search(disease_ontology_id="MONDO:0005061")
        assert seen[0]["include_descendants"] == "true"


class TestContainers:
    def test_a_cohort_defaults_its_total_to_the_rows(self):
        assert Cohort([CohortSample(sample="S1")]).total == 1

    def test_single_cell_carries_the_study_row(self):
        out = SingleCellSamples(
            [SingleCellSample(sample_accession="GSM1", cells=10)],
            n_samples_total=1,
        )
        assert out.n_samples_total == 1
        assert out.study is None  # absent rather than invented

    def test_microbes_reports_whether_it_could_measure(self):
        out = Microbes([MicrobeOrganism(organism="HPV16")], measurable=False)
        assert out.measurable is False
        assert out.detections == []
        assert out.control_kingdoms == []


class TestParquetRefuses:
    @pytest.mark.parametrize(
        ("method", "kwargs"),
        [
            ("sample_search", {"tissue": "liver"}),
            ("fetch_single_cell", {"accession": "GSE1"}),
            ("fetch_microbes", {"accession": "GSM1"}),
        ],
    )
    def test_the_dump_has_neither_table(self, method, kwargs):
        from seqout.clients.parquet import SeqoutParquetClient
        from seqout.exception import SeqoutError

        pq = SeqoutParquetClient.__new__(SeqoutParquetClient)
        with pytest.raises(SeqoutError, match="REST API"):
            getattr(pq, method)(**kwargs)


class TestSupplementary:
    """The processed files a submitter uploaded, listed before they are fetched."""

    @pytest.fixture(autouse=True)
    def _patch(self, monkeypatch):
        # monkeypatch: a property left on the shared Dataset leaks into other tests.
        self._monkeypatch = monkeypatch

    def _dataset(self, accession, *, meta=None, samples=None, detail=None):
        from seqout.dataset import Dataset

        class Client:
            pass

        for name, value in (
            ("meta", meta),
            ("samples", samples or []),
            ("detail", detail),
        ):
            self._monkeypatch.setattr(
                Dataset, name, property(lambda self, v=value: v), raising=False
            )
        return Dataset(Client(), accession)

    def _record(self, **kw):
        return type("Rec", (), kw)()

    def test_a_series_lists_its_own_and_every_sample_s(self):
        d = self._dataset(
            "GSE1",
            meta=self._record(supplementary_data=[("ftp://x/series.tar", "TAR")]),
            samples=[
                self._record(accession="GSM1", supplementary_data=["ftp://x/a.gz"]),
                self._record(accession="GSM2", supplementary_data=["ftp://x/b.gz"]),
            ],
        )
        out = d.supplementary
        assert [f.file for f in out] == ["series.tar", "a.gz", "b.gz"]
        # None marks the series' own files.
        assert [f.sample for f in out.series] == [None]
        assert [f.sample for f in out.per_sample] == ["GSM1", "GSM2"]

    def test_the_type_survives_when_the_archive_gives_one(self):
        d = self._dataset(
            "GSE1", meta=self._record(supplementary_data=[("ftp://x/s.tar", "TAR")])
        )
        assert d.supplementary.root[0].type == "TAR"

    def test_geos_literal_none_is_not_a_file(self):
        # GEO records {"#text": "NONE"} for a sample that carries nothing.
        d = self._dataset(
            "GSE1",
            meta=self._record(supplementary_data=None),
            samples=[
                self._record(
                    accession="GSM1",
                    supplementary_data=[{"#text": "NONE", "@type": "unknown"}],
                )
            ],
        )
        assert len(d.supplementary) == 0

    def test_a_sample_lists_only_its_own(self):
        # A read through the series answers with the whole series.
        d = self._dataset(
            "GSM1",
            detail=self._record(
                sample=self._record(supplementary_data=["ftp://x/mine.gz"])
            ),
        )
        out = d.supplementary
        assert [(f.sample, f.file) for f in out] == [("GSM1", "mine.gz")]

    def test_a_study_with_no_files_is_empty_not_an_error(self):
        d = self._dataset("SRP1", meta=self._record(supplementary_data=None))
        assert len(d.supplementary) == 0
