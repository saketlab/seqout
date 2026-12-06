"""Offline regression tests for v0.3.0 parity and correctness fixes."""

from __future__ import annotations

import csv
import socket
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
import requests
from pydantic import ValidationError

from seqout import (
    SearchParams,
    SeqoutCounts,
    bind_counts,
)
from seqout.clients.api import SeqoutAPIClient
from seqout.clients.parquet import SeqoutParquetClient
from seqout.counts import _use_gene_names
from seqout.counts_model import CountMatrix, SuppFile, Unit, _prefer
from seqout.counts_names import Role, spatial_asset_name
from seqout.counts_readers import read_table
from seqout.dataset import Dataset, join_samples
from seqout.models.api_models import (
    BamFile,
    BamFiles,
    SearchResponse,
    SearchResult,
    StructuredSearchParams,
    StudyExperimentsResult,
    StudyRunsResult,
)
from seqout.models.cohort_models import (
    CohortSample,
    MicrobeDetection,
    MicrobeOrganism,
    Microbes,
    SingleCellSample,
)
from seqout.models.disease_models import DiseaseProject
from seqout.models.pentimento_models import TissueMicrobeRate


class TestGeneNamesAndOuterBind:
    def test_use_gene_names_handles_nan_and_preserves_gene_id(self):
        ad = pytest.importorskip("anndata")
        var = pd.DataFrame(
            {"gene_name": ["TP53", np.nan, "  ", "TP53"]},
            index=[
                "ENSG00000141510",
                "ENSG00000012048",
                "ENSG00000171862",
                "ENSG00000157764",
            ],
        )
        adata = ad.AnnData(X=np.ones((2, 4), dtype=np.float32), var=var)
        _use_gene_names(adata)
        assert list(adata.var_names) == [
            "TP53",
            "ENSG00000012048",
            "ENSG00000171862",
            "TP53-1",
        ]
        assert "nan" not in list(adata.var_names)
        assert list(adata.var["gene_id"]) == [
            "ENSG00000141510",
            "ENSG00000012048",
            "ENSG00000171862",
            "ENSG00000157764",
        ]

    def test_use_gene_names_reads_symbol_for_ensembl_ids_but_keeps_existing_symbols(
        self,
    ):
        ad = pytest.importorskip("anndata")
        ens = ad.AnnData(
            X=np.ones((1, 2), dtype=np.float32),
            var=pd.DataFrame(
                {"Symbol": ["ACTB", "GAPDH"]},
                index=["ENSG00000075624", "ENSG00000111640"],
            ),
        )
        _use_gene_names(ens)
        assert list(ens.var_names) == ["ACTB", "GAPDH"]
        assert list(ens.var["gene_id"]) == ["ENSG00000075624", "ENSG00000111640"]

        already = ad.AnnData(
            X=np.ones((1, 2), dtype=np.float32),
            var=pd.DataFrame({"symbol": ["G1", "G2"]}, index=["g1", "g2"]),
        )
        _use_gene_names(already)
        assert list(already.var_names) == ["g1", "g2"]

    def test_bind_counts_outer_coalesces_var_columns_across_units(self):
        ad = pytest.importorskip("anndata")
        a1 = ad.AnnData(
            X=np.ones((2, 2), dtype=np.float32),
            obs=pd.DataFrame(index=["c1", "c2"]),
            var=pd.DataFrame(
                {
                    "gene_name": ["TP53", "ACTB"],
                    "feature_type": ["Gene Expression"] * 2,
                },
                index=["ENSG1", "ENSG2"],
            ),
        )
        a2 = ad.AnnData(
            X=np.ones((2, 2), dtype=np.float32),
            obs=pd.DataFrame(index=["c3", "c4"]),
            var=pd.DataFrame(
                {
                    "gene_name": ["ACTB", "BRCA1"],
                    "feature_type": ["Gene Expression"] * 2,
                },
                index=["ENSG2", "ENSG3"],
            ),
        )
        out = bind_counts({"S1": a1, "S2": a2}, join="outer")
        assert out.var.loc["ENSG1", "gene_name"] == "TP53"
        assert out.var.loc["ENSG2", "gene_name"] == "ACTB"
        assert out.var.loc["ENSG3", "gene_name"] == "BRCA1"
        assert out.var.loc["ENSG3", "feature_type"] == "Gene Expression"


class TestCountsManifestFragmentsModalitiesReaders:
    def test_manifest_includes_assay_and_fragments_keeps_cached_paths(self, tmp_path):
        c = SeqoutCounts("GSE1", cache_dir=tmp_path)
        c._files = [
            SuppFile("https://x/GSM1_rna_matrix.mtx.gz", Role.Mtx, "GSM1"),
            SuppFile("https://x/GSM1_rna_barcodes.tsv.gz", Role.Barcodes, "GSM1"),
            SuppFile("https://x/GSM1_rna_features.tsv.gz", Role.Features, "GSM1"),
            SuppFile("https://x/GSM1_atac_fragments.tsv.gz", Role.Skip, "GSM1"),
            SuppFile("https://x/GSM2_atac_fragments.tsv.gz", Role.Skip, "GSM2"),
        ]
        man = c.manifest()
        assert "assay" in man.columns
        assert list(man["assay"]) == ["rna"]

        cached_frag = tmp_path / "GSM1_atac_fragments.tsv.gz"
        cached_frag.write_bytes(b"frag")
        frags = c.fragments(download=False)
        by_sample = dict(zip(frags["sample"], frags["path"], strict=True))
        assert by_sample["GSM1"] == cached_frag
        assert by_sample["GSM2"] is None

    def test_modalities_caps_max_cells_per_sample_without_double_sampling(
        self, monkeypatch
    ):
        pytest.importorskip("anndata")

        def make_cm(sample: str, n_cells: int, n_genes: int) -> CountMatrix:
            cells = [f"BARCODE{i:02d}-1" for i in range(n_cells)]
            genes = [f"G{j}" for j in range(n_genes)]
            return CountMatrix(
                X=np.ones((n_cells, n_genes), dtype=np.float32),
                obs=pd.DataFrame(index=cells),
                var=pd.DataFrame(index=genes),
                kind="single_cell",
                evidence=["test"],
                fmt="10x_h5",
                accession=sample,
                source="f",
            )

        c = SeqoutCounts("GSE1")
        c._files = [
            SuppFile("https://x/GSM1_rna.h5", Role.H5, "GSM1"),
            SuppFile("https://x/GSM1_adt.h5", Role.H5, "GSM1"),
            SuppFile("https://x/GSM2_rna.h5", Role.H5, "GSM2"),
            SuppFile("https://x/GSM2_adt.h5", Role.H5, "GSM2"),
        ]
        monkeypatch.setattr(c, "_fetch", lambda urls, **_kw: [])
        monkeypatch.setattr(
            c,
            "_read",
            lambda u, **_kw: make_cm(
                u.sample or "S", 10, 5 if "rna" in u.files[0].name else 2
            ),
        )
        mods = c.modalities(max_cells=3, seed=42, progress=False)
        assert set(mods) == {"rna", "adt"}
        # 2 samples * 3 cells per sample = 6 aligned cells (not 3 total)
        assert mods["rna"].n_obs == 6
        assert mods["adt"].n_obs == 6
        assert list(mods["rna"].obs_names) == list(mods["adt"].obs_names)

    def test_read_table_preserves_gc_gene_in_cell_by_gene_and_drops_fpkm_beside_counts(
        self, tmp_path
    ):
        cell_tbl = tmp_path / "cell_by_gene.csv"
        cell_tbl.write_text(
            "cell_id,GC,TP53,ACTB\nAAACCTGAGAAACCAT-1,4,1,2\nAAACCTGAGAAACCGC-1,0,3,5\n"
        )
        x, obs, var = read_table(cell_tbl)
        assert x.shape == (2, 3)
        assert list(var.index) == ["GC", "TP53", "ACTB"]
        assert list(obs.index) == ["AAACCTGAGAAACCAT-1", "AAACCTGAGAAACCGC-1"]

        vendor_tbl = tmp_path / "vendor_counts.tsv"
        vendor_tbl.write_text(
            "gene_id\tgene_start\tentrez_id\tcount_S1\tcount_S2\tFPKM_S1\tFPKM_S2\n"
            "ENSG1\t100\t7157\t10\t20\t1.5\t2.5\n"
            "ENSG2\t200\t60\t30\t40\t3.5\t4.5\n"
        )
        vx, vobs, vvar = read_table(vendor_tbl)
        assert vx.shape == (2, 2)
        assert list(vobs.index) == ["count_S1", "count_S2"]
        assert "entrez_id" in vvar.columns
        assert "FPKM_S1" in vvar.columns

    def test_spatial_asset_name_anchored_and_prefer_unique_series_labels(self):
        assert (
            spatial_asset_name("GSM1_tissue_positions.csv.gz") == "tissue_positions.csv"
        )
        assert spatial_asset_name("GSM1_tissue_positions_extra.csv") is None
        assert spatial_asset_name("GSM1_scalefactors_json_backup.json") is None

        u1 = Unit(
            label="counts",
            fmt="table",
            files=[SuppFile("https://x/a/counts.tsv", Role.Table, None)],
            sample=None,
        )
        u2 = Unit(
            label="counts",
            fmt="table",
            files=[SuppFile("https://x/b/counts.tsv", Role.Table, None)],
            sample=None,
        )
        out = _prefer([u1, u2], assay="rna")
        assert len({u.label for u in out}) == 2


class TestModelsAndCsv:
    def test_an_empty_container_leaves_the_csv_on_disk_alone(self, tmp_path):
        out = tmp_path / "microbes.csv"
        out.write_text("kept\n", encoding="utf-8")
        Microbes([]).to_csv(out)
        assert out.read_text(encoding="utf-8") == "kept\n"

    def test_base_container_to_csv_handles_extra_fields(self, tmp_path):
        c = Microbes(
            [
                MicrobeOrganism.model_validate(
                    {"organism": "HPV16", "class": "virus", "extra_a": 1}
                ),
                MicrobeOrganism.model_validate(
                    {"organism": "HPV18", "class": "virus", "extra_b": 2}
                ),
            ]
        )
        out = tmp_path / "microbes.csv"
        c.to_csv(out)
        with out.open(encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 2
        assert rows[0]["class_"] == "virus"
        assert "class" not in rows[0]
        assert rows[0]["extra_a"] == "1"
        assert rows[1]["extra_b"] == "2"

    def test_class_lifted_without_duplicate_and_parity_fields_declared(self):
        org = MicrobeOrganism.model_validate({"organism": "HPV16", "class": "virus"})
        assert org.class_ == "virus"
        assert "class" not in org.model_dump()

        det = MicrobeDetection.model_validate({"organism": "HPV16", "class": "virus"})
        assert det.class_ == "virus"
        assert "class" not in det.model_dump()

        rate = TissueMicrobeRate.model_validate({"organism": "HPV16", "class": "virus"})
        assert rate.class_ == "virus"
        assert "class" not in rate.model_dump()

        cs = CohortSample(sample="GSM1", cell_count=500, gene_count=2000)
        assert (cs.cell_count, cs.gene_count) == (500, 2000)

        sc = SingleCellSample(
            sample_accession="GSM1",
            species_hit_reads=100,
            species_hit_fraction=0.95,
            species_runner_up="Mus musculus",
            species_margin=0.9,
        )
        assert sc.species_hit_reads == 100
        assert sc.species_margin == 0.9

        dp = DiseaseProject(
            study_accession="GSE1",
            organism="Homo sapiens",
            reads_male=10,
            categories=["Cancers"],
            nord_types=["rare"],
        )
        assert dp.organism == "Homo sapiens"
        assert dp.categories == ["Cancers"]

    def test_search_params_scalar_wrap_and_structured_unwrap_and_cursor_sort(self):
        sp = SearchParams(
            q="liver",
            country="Japan",
            library_strategy="RNA-Seq",
            exclude_ontology="mesh",
        )
        assert sp.country == ["Japan"]
        assert sp.library_strategy == ["RNA-Seq"]
        assert sp.exclude_ontology == ["MeSH"]

        st = StructuredSearchParams(
            q="liver",
            country=["Japan"],
            library_strategy=["RNA-Seq"],
            cursor_sort="123.4",
        )
        assert st.country == "Japan"
        assert st.library_strategy == "RNA-Seq"
        assert st.cursor_sort == "123.4"

        with pytest.raises(ValidationError):
            StructuredSearchParams(q="liver", country=["Japan", "India"])


class TestClientAndDatasetParity:
    def test_search_total_skips_uncountable_filters_and_iter_breaks_on_empty(
        self, monkeypatch
    ):
        sq = SeqoutAPIClient()
        calls: list[str] = []
        monkeypatch.setattr(sq, "_get", lambda **kw: calls.append(kw["url"]))

        assert sq._search_total(SearchParams(q="liver", date_from="2024-01-01")) is None
        assert sq._search_total(SearchParams(q="liver", long_read=True)) is None
        assert calls == []

        pages = [
            SearchResponse(
                results=[SearchResult(accession="GSE1", title="T1")],
                took_ms=1.0,
                next_cursor={"rank": 1.0, "accession": "GSE1"},
            ),
            SearchResponse(
                results=[],
                took_ms=1.0,
                next_cursor={"rank": 1.0, "accession": "GSE1"},
            ),
        ]
        idx = {"n": 0}

        def fake_page(_params):
            p = pages[idx["n"]]
            idx["n"] += 1
            return p

        monkeypatch.setattr(sq, "_fetch_search_page", fake_page)
        got = list(sq._iter_search_pages(SearchParams(q="liver")))
        assert [r.accession for r in got] == ["GSE1"]
        assert idx["n"] == 2

    def test_fetch_samples_case_insensitive_and_ontology_descendants_validated(
        self, monkeypatch
    ):
        sq = SeqoutAPIClient()
        seen = []
        monkeypatch.setattr(sq, "_get", lambda **kw: seen.append(kw["url"]) or [])
        sq.fetch_samples("gse123")
        assert seen == [f"{sq._base_url}/geo/series/gse123/samples"]

        with pytest.raises(ValueError, match="not an ontology"):
            sq.ontology_descendants("liver", ontology="BOGUS")

    def test_sample_search_stops_on_stale_offset_and_paper_accepts_positional_id(
        self, monkeypatch
    ):
        sq = SeqoutAPIClient()
        calls = {"n": 0}

        def fake_get(**kw):
            calls["n"] += 1
            return kw["response_model"].model_validate(
                {
                    "samples": [{"sample": "GSM1"}],
                    "total": 10,
                    "count": 1,
                    "next_offset": 0,
                }
            )

        monkeypatch.setattr(sq, "_get", fake_get)
        cohort = sq.sample_search(tissue="liver", limit=5)
        assert len(cohort) == 1
        assert calls["n"] == 1

        got_params = []
        monkeypatch.setattr(
            sq,
            "_get_or_none",
            lambda url, model, params=None: got_params.append(params) or None,
        )
        sq.paper("34764296")
        sq.paper(34764296)
        sq.paper("10.1038/s41467-021-26864-x")
        assert got_params == [
            {"pmid": "34764296"},
            {"pmid": "34764296"},
            {"doi": "10.1038/s41467-021-26864-x"},
        ]
        with pytest.raises(ValueError, match="neither"):
            sq.paper("https://doi.org/10.1038/x")
        with pytest.raises(ValueError, match="not both"):
            sq.paper("34764296", pmid="34764296")
        with pytest.raises(ValueError, match="give id"):
            sq.paper()

    def test_dataset_prj_child_scoping_dedup_and_bams_error_propagation(self):
        class FakeClient:
            def resolve_bioproject(self, acc):
                return "SRP99" if acc == "PRJNA99" else None

            def fetch_run(self, acc):
                return StudyRunsResult(run_accession=acc, experiment_accession="SRX1")

            def fetch_sample_detailed_metadata(self, acc):
                return SimpleNamespace(
                    experiment=StudyExperimentsResult(accession=acc),
                    runs=[
                        StudyRunsResult(run_accession="SRR1", experiment_accession=acc)
                    ],
                )

            def resolve_study(self, _acc):
                return "SRP99"

            def linked_geo(self, _acc):
                return None

            def fetch_bams(self, _study):
                resp = requests.Response()
                resp.status_code = 500
                msg = "server error"
                raise requests.HTTPError(msg, response=resp)

            def fetch_study_experiments(self, _study):
                return [
                    SimpleNamespace(
                        model_dump=lambda mode="json": {
                            "accession": "SRX1",
                            "samples": ["S1"],
                            "title": "A",
                        }
                    ),
                    SimpleNamespace(
                        model_dump=lambda mode="json": {
                            "accession": "SRX2",
                            "samples": ["S1"],
                            "title": "B",
                        }
                    ),
                ]

            def fetch_project_enriched_metadata(self, _study):
                return SimpleNamespace(
                    model_dump=lambda mode="json": [
                        {"sample": "S1", "tissue": "liver"},
                        {"sample": "S1", "tissue": "blood"},
                    ]
                )

            def fetch_single_cell(self, _study):
                return []

        client = FakeClient()
        assert Dataset(client, "PRJNA99").project == "SRP99"
        assert [r.run_accession for r in Dataset(client, "SRR5").runs] == ["SRR5"]
        assert [e.accession for e in Dataset(client, "SRX1").experiments] == ["SRX1"]
        assert [r.run_accession for r in Dataset(client, "SRX1").runs] == ["SRR1"]

        # duplicate keys would multiply rows in the join
        ds = Dataset(client, "SRP99")
        ds.__dict__["samples"] = SimpleNamespace(
            model_dump=lambda mode="json": [
                {"accession": "SRX1", "samples": ["S1"], "title": "A"},
                {"accession": "SRX2", "samples": ["S1"], "title": "B"},
            ]
        )
        tbl = join_samples(ds, enriched=True, pentimento=False)
        assert len(tbl) == 1
        assert tbl.loc[0, "sample"] == "S1"

        # 500 error in bams is propagated, not swallowed
        with pytest.raises(requests.HTTPError):
            _ = Dataset(client, "SRP99").bams

    def test_parquet_exact_membership_and_empty_samples_ref(self, tmp_path):
        import duckdb

        conn = duckdb.connect()
        conn.execute(
            "COPY (SELECT 'GSE1' AS accession, '[\"GSM10\"]' AS samples_ref "
            "UNION ALL SELECT 'GSE2', '[\"GSM1\"]' "
            "UNION ALL SELECT 'GSE3', '[]') "
            f"TO '{tmp_path / 'geo_series.parquet'}' (FORMAT PARQUET)"
        )
        conn.execute(
            "COPY (SELECT 'GSE2' AS canonical_accession, 'geo' AS source, "
            '\'{"sra": "SRP10"}\' AS aliases '
            "UNION ALL SELECT 'GSE9', 'geo', '{\"sra\": \"SRP1\"}') "
            f"TO '{tmp_path / 'unified_metadata.parquet'}' (FORMAT PARQUET)"
        )
        conn.execute(
            "COPY (SELECT 'SRP10' AS study, '[\"SRS10\"]' AS samples "
            "UNION ALL SELECT 'SRP1', '[\"SRS1\"]') "
            f"TO '{tmp_path / 'sra_experiments.parquet'}' (FORMAT PARQUET)"
        )
        conn.close()

        pq = SeqoutParquetClient()
        pq.set_source(str(tmp_path))
        try:
            assert pq.gsm_series("GSM1") == "GSE2"
            assert pq.linked_geo("SRP1") == "GSE9"
            assert pq.resolve_study("SRS1") == "SRP1"
            assert len(pq.fetch_samples("GSE3")) == 0
        finally:
            pq.close()

    def test_ftp_fetch_replaces_existing_destination_and_preserves_global_socket(
        self, monkeypatch, tmp_path
    ):
        from seqout import counts_ftp

        orig_socket = socket.socket
        monkeypatch.setattr(counts_ftp, "_ftp_blocked", False)

        class _FakeFTP:
            def size(self, _p):
                return 3

            def retrbinary(self, _cmd, cb, **_kw):
                cb(b"new")

            def quit(self):
                pass

        monkeypatch.setattr(counts_ftp, "_connect", lambda _h: _FakeFTP())
        dest = tmp_path / "existing.mtx.gz"
        dest.write_bytes(b"old")
        assert counts_ftp.fetch("ftp://host/path/existing.mtx.gz", dest) is True
        assert dest.read_bytes() == b"new"
        assert socket.socket is orig_socket

    def test_fetch_bams_returns_empty_on_404_and_raises_on_500(self, monkeypatch):
        sq = SeqoutAPIClient()

        def fail_with(code: int):
            r = requests.Response()
            r.status_code = code

            def boom(**_kw):
                raise requests.HTTPError(response=r)

            return boom

        monkeypatch.setattr(sq, "_sender", fail_with(404))
        assert isinstance(sq.fetch_bams("SRP1"), BamFiles)
        assert len(sq.fetch_bams("SRP1")) == 0

        monkeypatch.setattr(sq, "_sender", fail_with(500))
        with pytest.raises(requests.HTTPError):
            sq.fetch_bams("SRP1")
        assert BamFile(filename="x.bam").filename == "x.bam"
