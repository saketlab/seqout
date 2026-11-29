"""Offline tests for v0.3.0 fixes, wire contracts, and new endpoints."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import seqout
from seqout import (
    SeqoutError,
    connect,
    country_code_to_name,
    country_name_to_code,
    microbe_detections,
)
from seqout.cli.cli import cmd_enriched, cmd_similar, main
from seqout.cli.collections import add_parser as add_collection_parser
from seqout.cli.collections import cmd_collection
from seqout.cli.save import save_rows
from seqout.clients.api import SeqoutAPIClient
from seqout.clients.parquet import SeqoutParquetClient
from seqout.counts import SeqoutCounts
from seqout.counts_model import Role, SuppFile
from seqout.dataset import Dataset
from seqout.models.api_models import BamFile, BamFiles, SearchResult, SearchResults
from seqout.search_plan import apply_plan, plan_search


def _mock_client(handler):
    sq = SeqoutAPIClient()
    calls: list[tuple[str, dict | None]] = []

    def fake_sender(url, params=None, response_model=None):
        calls.append((url, params))
        payload = handler(url, params)
        return response_model.model_validate(payload)

    def fake_poster(url, json=None, response_model=None):
        calls.append((url, json))
        payload = handler(url, json)
        return response_model.model_validate(payload)

    sq._sender = fake_sender
    sq._poster = fake_poster
    return sq, calls


def test_connect_rejects_unknown_backend():
    with pytest.raises(ValueError, match="backend must be 'api' or 'parquet'"):
        connect("sqlite")


def test_seqout_error_exported_at_top_level():
    assert "SeqoutError" in seqout.__all__
    assert seqout.SeqoutError is SeqoutError


def test_fetch_microbes_sends_exclude_background_wire_param():
    sq, calls = _mock_client(
        lambda _url, _params: {
            "accession": "GSM1",
            "measurable": True,
            "n_runs": 1,
            "by_organism": [],
            "detections": [],
            "by_kingdom": {},
            "control_kingdoms": [],
        }
    )
    sq.fetch_microbes("GSM1")
    assert calls[-1][1]["exclude_background"] == "true"
    assert "include_background" not in calls[-1][1]

    sq.fetch_microbes("GSM1", include_background=True)
    assert calls[-1][1]["exclude_background"] == "false"


def test_sample_search_accepts_has_matrix_and_single_cell_flag():
    sq, calls = _mock_client(
        lambda _url, _params: {"total": 1, "samples": [{"sample": "GSM1"}]}
    )
    res = sq.sample_search(single_cell="flag", limit=5)
    assert len(res) == 1
    assert calls[-1][1]["single_cell_only"] == "true"

    sq.sample_search(tissue="liver", has_matrix=True, limit=5)
    assert calls[-1][1]["has_matrix"] == "true"


def test_fetch_single_cell_all_rows_and_microbe_detections():
    sq, calls = _mock_client(
        lambda _url, _params: {
            "study_accession": "GSE1",
            "n_samples_detailed": 1,
            "samples": [
                {
                    "sample_accession": "GSM1",
                    "cells": 100,
                    "screened": True,
                    "sc_stats": [],
                    "sc_stats_scanned": False,
                    "detections": [
                        {
                            "organism": "Hepatitis B virus",
                            "kingdom": "viral",
                            "tier": "confirmed",
                            "breadth_frac": 0.42,
                        }
                    ],
                }
            ],
        }
    )
    sc = sq.single_cell("GSE1", all_rows=True)
    assert calls[-1][1]["all_rows"] == "true"
    assert sc[0].screened is True
    assert len(sc[0].detections) == 1
    assert sc[0].detections[0]["tier"] == "confirmed"

    flat = microbe_detections(sc)
    assert len(flat) == 1
    assert flat.loc[0, "sample"] == "GSM1"
    assert flat.loc[0, "organism"] == "Hepatitis B virus"


def test_search_nl_supports_source_dry_run_and_warns_on_excluded():
    sq, calls = _mock_client(
        lambda _url, _params: {
            "total": 0,
            "took_ms": 1.2,
            "results": [],
            "parsed": {
                "q": "liver",
                "filters": {"organism": "Homo sapiens"},
                "excluded": ["mouse"],
                "warnings": [],
            },
        }
    )
    with pytest.warns(UserWarning, match="mouse"):
        res = sq.search_nl("human liver not mouse", source="geo", dry_run=True)
    assert len(res) == 0
    assert calls[-1][1]["source"] == "geo"
    assert calls[-1][1]["dry_run"] == "true"


def test_search_plan_prefers_published_at_over_updated_at():
    rows = [
        SearchResult(
            accession="GSE_OLD_PUB",
            title="Old published",
            source="geo",
            published_at="2020-05-01",
            updated_at="2025-01-01",
        ),
        SearchResult(
            accession="GSE_NEW_PUB",
            title="New published",
            source="geo",
            published_at="2024-06-01",
            updated_at="2024-06-02",
        ),
        SearchResult(
            accession="GSE_FALLBACK",
            title="Fallback",
            source="geo",
            published_at=None,
            updated_at="2023-03-01",
        ),
    ]
    plan = plan_search(
        "liver",
        sortby="year",
        order="desc",
        assay_l1="Transcriptomic",
        date_from="2023-01-01",
    )
    kept = apply_plan(rows, plan)
    assert [r.accession for r in kept] == ["GSE_NEW_PUB", "GSE_FALLBACK"]

    sr = SearchResults(rows)
    assert [r.accession for r in sr.most_recent(2)] == ["GSE_NEW_PUB", "GSE_FALLBACK"]


def test_fetch_similar_and_dataset_similar():
    sq, calls = _mock_client(
        lambda _url, _params: {
            "accession": "GSE168652",
            "total": 2,
            "similar": [
                {
                    "accession": "GSE100001",
                    "distance": 0.12,
                    "title": "Tumor scRNA",
                    "organisms": ["Homo sapiens"],
                    "source": "geo",
                },
                {
                    "accession": "GSE100002",
                    "distance": 0.18,
                    "title": "Cancer atlas",
                    "organisms": None,
                    "source": "geo",
                },
            ],
        }
    )
    sim = sq.similar("gse168652", limit=2)
    assert calls[-1][0].endswith("/project/GSE168652/similar")
    assert calls[-1][1] == {"limit": 2}
    assert sim.accession == "GSE168652"
    assert [s.accession for s in sim] == ["GSE100001", "GSE100002"]
    assert sim[1].organisms == []

    ds = Dataset(sq, "GSE168652")
    assert len(ds.similar) == 2


def test_convert_accessions_chunks_at_200_and_validates_db():
    seen_chunks: list[int] = []

    def handler(_url, payload):
        seen_chunks.append(len(payload["accessions"]))
        return {
            "total": len(payload["accessions"]),
            "results": [
                {
                    "input": a,
                    "valid": True,
                    "exists": True,
                    "kind": "series",
                    "database": "geo",
                    "project": a,
                    "related": {"sra": ["SRP1"]},
                    "targets": ["SRP1"] if payload.get("db") == "sra" else None,
                }
                for a in payload["accessions"]
            ],
        }

    sq, _ = _mock_client(handler)
    accs = [f"GSE{i}" for i in range(250)]
    out = sq.convert(accs, db="sra")
    assert seen_chunks == [200, 50]
    assert len(out) == 250
    assert out[0].targets == ["SRP1"]

    assert len(sq.convert([])) == 0
    with pytest.raises(ValueError, match="db must be one of"):
        sq.convert("GSE1", db="nope")


def test_fetch_tissue_microbes_filters_client_side():
    sq, _ = _mock_client(
        lambda _url, _params: {
            "min_studies": 2,
            "min_screened": 200,
            "tissues": [
                {"cohort": "human", "tissue": "liver", "screened": 500},
                {"cohort": "mouse", "tissue": "liver", "screened": 300},
            ],
            "cells": [
                {
                    "cohort": "human",
                    "tissue": "liver",
                    "organism": "Hepatitis B virus",
                    "class": "virus",
                    "is_background": False,
                    "screened": 500,
                    "positives": 25,
                    "studies": 6,
                    "rate_pct": 5.0,
                },
                {
                    "cohort": "human",
                    "tissue": "liver",
                    "organism": "Cutibacterium acnes",
                    "class": "bacteria",
                    "is_background": True,
                    "screened": 500,
                    "positives": 100,
                    "studies": 10,
                    "rate_pct": 20.0,
                },
                {
                    "cohort": "mouse",
                    "tissue": "liver",
                    "organism": "Murine leukemia virus",
                    "class": "virus",
                    "is_background": False,
                    "screened": 300,
                    "positives": 15,
                    "studies": 4,
                    "rate_pct": 5.0,
                },
            ],
        }
    )
    res = sq.tissue_microbes(
        cohort="human", tissue="LIVER", organism="hepatitis", exclude_background=True
    )
    assert len(res) == 1
    assert res[0].organism == "Hepatitis B virus"
    assert res[0].class_ == "virus"
    assert res.min_studies == 2
    assert len(res.tissues) == 1

    with pytest.raises(ValueError, match="cohort must be one of"):
        sq.tissue_microbes(cohort="rat")  # type: ignore[arg-type]


def test_fetch_sample_values_lists_columns_and_top_values():
    def handler(url, _params):
        if url.endswith("/stats/enriched"):
            return {
                "enriched_projects": 100,
                "enriched_samples": 1000,
                "columns": [{"name": "tissue", "filled": 900, "distinct": 120}],
            }
        return {
            "column": "tissue",
            "values": [{"value": "liver", "count": 400}],
        }

    sq, calls = _mock_client(handler)
    cols = sq.list_sample_values()
    assert len(cols) == 1
    assert cols.enriched_projects == 100
    assert cols[0].name == "tissue"

    vals = sq.list_sample_values("TISSUE", limit=10)
    assert calls[-1][0].endswith("/stats/enriched/tissue")
    assert calls[-1][1] == {"limit": 10}
    assert vals[0].value == "liver"

    with pytest.raises(ValueError, match="unknown sample column"):
        sq.list_sample_values("not_a_col")


def test_fetch_last_updated_and_search_investigators():
    def handler(url, _params):
        if url.endswith("/stats/last-updated"):
            return {
                "last_updated": "2026-11-19T00:00:00Z",
                "by_source": {
                    "geo": "2026-11-19T00:00:00Z",
                    "sra": "2026-11-18T00:00:00Z",
                },
                "server_version": "1.9.0",
            }
        return {
            "matched_projects": 42,
            "scoped_projects": 40,
            "covered_projects": 30,
            "senior_only": True,
            "total": 1,
            "investigators": [
                {
                    "name": "Jane Doe",
                    "n_projects": 8,
                    "n_papers": 6,
                    "center_name": "Institute X",
                }
            ],
        }

    sq, calls = _mock_client(handler)
    lu = sq.last_updated()
    assert lu.server_version == "1.9.0"
    assert len(lu) == 2
    assert lu.by_source["geo"] == "2026-11-19T00:00:00Z"

    inv = sq.search_investigators("liver", organism="Homo sapiens", limit=10)
    assert calls[-1][1]["senior_only"] == "true"
    assert calls[-1][1]["organism"] == "Homo sapiens"
    assert inv.matched_projects == 42
    assert inv[0].name == "Jane Doe"


def test_country_helpers_support_alpha2_alpha3_aliases_and_country_projects():
    assert country_code_to_name("IN") == "India"
    assert country_code_to_name("ind") == "India"
    assert country_code_to_name("us") == "United States of America"
    assert country_name_to_code("united states") == "USA"
    assert country_name_to_code("United States", alpha2=True) == "US"
    assert country_name_to_code("UK", alpha2=True) == "GB"
    assert country_name_to_code("Taiwan", alpha2=True) == "TW"

    sq, calls = _mock_client(
        lambda _url, _params: {"total": 0, "count": 0, "offset": 0, "results": []}
    )
    sq.country_projects("India", limit=10)
    assert "/country/IN/projects" in calls[-1][0]
    sq.country_projects("IND", limit=10)
    assert "/country/IN/projects" in calls[-1][0]


def test_map_to_ontology_validates_exact_mode_and_strips_nan():
    sq, _ = _mock_client(
        lambda _url, _params: {
            "name": "T cell",
            "xrefs": ["CL:0000084", "UBERON:0000178"],
            "has_children": False,
            "synonyms": [],
        }
    )
    df = pd.DataFrame({"cell": [" T cell ", float("nan")]})
    out = sq.map_to_ontology(df, "cell", ontology="cl", fuzzy=False)
    assert out.loc[0, "cell_ontology_id"] == "CL:0000084"
    assert pd.isna(out.loc[1, "cell_ontology_id"])

    with pytest.raises(ValueError, match="not an ontology in the graph"):
        sq.map_to_ontology(df, "cell", ontology="INVALID", fuzzy=False)


def test_dataset_bams_narrows_to_run_and_propagates_seqout_error():
    class FakeRest:
        def resolve_study(self, _acc):
            return "SRP1"

        def fetch_bams(self, _study):
            return BamFiles(
                [
                    BamFile(
                        run_accession="SRR1",
                        experiment_accession="SRX1",
                        filename="a.bam",
                    ),
                    BamFile(
                        run_accession="SRR2",
                        experiment_accession="SRX2",
                        filename="b.bam",
                    ),
                ]
            )

    assert [b.run_accession for b in Dataset(FakeRest(), "SRR1").bams] == ["SRR1"]
    assert list(Dataset(FakeRest(), "SRR999").bams) == []

    pq = SeqoutParquetClient()
    with pytest.raises(SeqoutError):
        _ = Dataset(pq, "SRP1").bams
    pq.close()


def test_dataset_recognises_crs_sample():
    assert Dataset(SeqoutAPIClient(), "CRS000001").kind == "sample"


def test_parquet_execute_query_expands_self_join_and_close_resets_conn():
    pq = SeqoutParquetClient()
    captured: list[str] = []

    class FakeRel:
        def df(self):
            return pd.DataFrame({"a": [1]})

    class FakeConn:
        closed = False

        def execute(self, sql, params=None):
            captured.append(sql)
            return FakeRel()

        def close(self):
            self.closed = True

    conn = FakeConn()
    pq._conn = conn
    pq.execute_query(
        "SELECT a.accession FROM geo_series a "
        "JOIN geo_series b ON a.accession = b.accession"
    )
    assert (
        len(
            re.findall(
                r'read_parquet\("https://seqout\.org/data/geo_series\.parquet"\)',
                captured[0],
            )
        )
        == 2
    )
    pq.close()
    assert conn.closed is True


def test_counts_sample_first_and_matrix_genes_max_cells(tmp_path):
    csv1 = tmp_path / "GSM1_counts.tsv"
    csv2 = tmp_path / "GSM2_counts.tsv"
    df = pd.DataFrame(
        {"c1": [1, 2, 3], "c2": [4, 5, 6], "c3": [7, 8, 9]},
        index=["TP53", "EGFR", "ACTB"],
    )
    df.to_csv(csv1, sep="\t")
    df.to_csv(csv2, sep="\t")

    class Stub:
        def fetch_geo_sample_detailed_metadata(self, _a): ...
        def download_files(self, urls, out_dir, **kw): ...

    c = SeqoutCounts("GSE123", client=Stub(), cache_dir=tmp_path, progress=False)
    c._files = [
        SuppFile(str(csv1), Role.Table, "GSM1"),
        SuppFile(str(csv2), Role.Table, "GSM2"),
    ]
    mat = c.matrix(sample="first", genes=["TP53", "ACTB"], max_cells=2, seed=42)
    assert mat.X.shape == (2, 2)
    assert list(mat.var.index) == ["TP53", "ACTB"]
    assert np.sum(mat.X) > 0


def test_cli_similar_enriched_collection_and_save_xls(tmp_path, monkeypatch, capsys):
    sq, _ = _mock_client(
        lambda url, _params: (
            {
                "accession": "GSE168652",
                "total": 1,
                "similar": [
                    {
                        "accession": "GSE999",
                        "distance": 0.1,
                        "title": "Neighbor",
                        "organisms": ["Homo sapiens"],
                        "source": "geo",
                    }
                ],
            }
            if "/similar" in url
            else {
                "accession": "GSE168652",
                "n_samples": 1,
                "version": "v3",
                "samples": [{"sample": "GSM1", "tissue": "liver"}],
            }
        )
    )
    monkeypatch.setattr("seqout.cli.cli.connect_to_seqout", lambda **_: sq)
    monkeypatch.setattr("seqout.cli.tables.connect_to_seqout", lambda **_: sq)

    out_tsv = tmp_path / "sim.tsv"
    cmd_similar("GSE168652", 5, out_tsv)
    assert "GSE999" in out_tsv.read_text()

    cmd_enriched("GSE168652")
    captured = capsys.readouterr()
    assert "GSM1" in captured.out

    # main() dispatches: seqout similar GSE168652 -n 3 -o ...
    out_tsv2 = tmp_path / "sim2.tsv"
    monkeypatch.setattr(
        "sys.argv", ["seqout", "similar", "GSE168652", "-n", "3", "-o", str(out_tsv2)]
    )
    main()
    assert "GSE999" in out_tsv2.read_text()

    # collection CLI rejects unexpected key and --facets with -f
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command")
    add_collection_parser(sub)
    with pytest.raises(SystemExit):
        cmd_collection(parser.parse_args(["collection", "spatial", "EXTRA"]))
    with pytest.raises(SystemExit):
        cmd_collection(
            parser.parse_args(["collection", "spatial", "--facets", "-f", "year=2024"])
        )

    # save.py gives a clear message on legacy .xls
    with pytest.raises(SystemExit, match=r"\.xls"):
        save_rows([{"a": 1}], Path(tmp_path / "out.xls"))
