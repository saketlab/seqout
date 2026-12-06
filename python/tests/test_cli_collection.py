import pytest

from seqout.cli.collections import VIEWS, parse_filters
from seqout.cli.save import save_rows
from seqout.clients.api import SeqoutAPIClient


@pytest.mark.parametrize("view", sorted(VIEWS))
def test_every_view_has_its_client_methods(view):
    stem = view.replace("-", "")
    assert hasattr(SeqoutAPIClient, f"fetch_{stem}_projects")
    assert hasattr(SeqoutAPIClient, f"fetch_{stem}_facets")


def test_filters_are_typed_from_the_method_signature():
    got = parse_filters(
        SeqoutAPIClient.fetch_singlecell_projects,
        ["tissue=kidney", "has-matrix=true", "year=2024"],
    )
    assert got == {"tissue": "kidney", "has_matrix": True, "year": 2024}


@pytest.mark.parametrize("pair", ["colour=red", "tissue", "limit=5", "year=soon"])
def test_a_bad_filter_is_refused(pair):
    with pytest.raises(SystemExit):
        parse_filters(SeqoutAPIClient.fetch_singlecell_projects, [pair])


@pytest.mark.parametrize("suffix", [".csv", ".tsv", ".json", ".parquet", ".rds"])
def test_rows_save_to_every_format(tmp_path, suffix):
    pytest.importorskip("rdata")
    rows = [
        {"id": "GSE1", "tissues": ["liver", "gut"], "n": 3, "note": None, "ok": True},
        {"id": "GSE2", "tissues": [], "n": None, "note": None, "ok": None},
    ]
    out = tmp_path / f"t{suffix}"
    save_rows(rows, out)
    assert out.stat().st_size > 0
    if suffix == ".csv":
        assert out.read_text().splitlines()[:2] == [
            "id,tissues,n,note,ok",
            "GSE1,liver; gut,3.0,,True",
        ]
    if suffix == ".parquet":
        import duckdb

        got = duckdb.read_parquet(str(out)).fetchall()
        assert got[0][1] == ["liver", "gut"]


def test_every_client_collection_is_a_view():
    names = dir(SeqoutAPIClient)
    stems = {
        n.removeprefix("fetch_").removesuffix("_facets")
        for n in names
        if n.startswith("fetch_") and n.endswith("_facets")
    }
    paired = {s for s in stems if f"fetch_{s}_projects" in names}
    assert paired == {v.replace("-", "") for v in VIEWS}


def test_bare_seqout_prints_help(monkeypatch, capsys):
    from seqout.cli.cli import main

    monkeypatch.setattr("sys.argv", ["seqout"])
    main()
    assert "Commands:" in capsys.readouterr().out


def test_download_picker_offers_the_combined_choices():
    from seqout.cli.cli import _download_choices

    kinds = ["metadata", "project_supp", "sample_supp", "runs"]
    groups = [{"kind": k, "label": k} for k in kinds]
    values = [c.value for c in _download_choices(groups)]
    assert values[-2:] == [[0, 1, 2], [0, 1, 2, 3]]
    # One group: nothing to combine.
    assert len(_download_choices(groups[:1])) == 1


def test_table_rows_flatten_to_one_column_per_field():
    from seqout.cli.tables import _table
    from seqout.dataset import flatten_records

    rows = [
        {"id": "GSM1", "kind": "SRA", "channels": [{"characteristics": {"age": "3"}}]},
        {"id": "GSM2", "kind": "SRA", "channels": [{"characteristics": {"age": "9"}}]},
    ]
    flat = flatten_records(rows)
    assert flat[0]["channels.characteristics.age"] == "3"
    # the column that differs between the rows comes before the constant one
    assert [c.header for c in _table("t", flat, 5).columns] == ["id", "age", "kind"]


def test_microbe_state_tells_unscreened_from_negative():
    from types import SimpleNamespace

    from seqout.search_plan import by_microbes, microbe_state

    def state(*, measured=None, viral=None, bacterial=None, known=True):
        row = SimpleNamespace(
            microbe_measured=measured,
            n_viral_organisms=viral,
            n_bacterial_organisms=bacterial,
        )
        summary = SimpleNamespace(root=[row] if known else [])
        client = SimpleNamespace(fetch_single_cell_summary=lambda _acc: summary)
        return microbe_state(client, "GSE1")

    assert state(known=False) is None
    assert state() is None
    assert state(measured=True, viral=0, bacterial=0) == "none"
    assert state(measured=True, viral=0, bacterial=2) == "found"

    # the search filter keeps the wanted state and drops the unscreened study
    rows = {"GSE1": (True, 1), "GSE2": (True, 0), "GSE3": (None, None)}

    def summary(acc):
        measured, viral = rows[acc]
        row = SimpleNamespace(
            microbe_measured=measured, n_viral_organisms=viral, n_bacterial_organisms=0
        )
        return SimpleNamespace(root=[row])

    client = SimpleNamespace(fetch_single_cell_summary=summary)
    hits = [SimpleNamespace(accession=a) for a in rows]
    assert [r.accession for r in by_microbes(client, hits, "found")] == ["GSE1"]
    assert [r.accession for r in by_microbes(client, hits, "none")] == ["GSE2"]


def test_sample_table_joins_the_three_sources_on_the_sample():
    from types import SimpleNamespace

    from seqout.dataset import Dataset

    def records(rows):
        return SimpleNamespace(model_dump=lambda mode: rows) if rows else []

    ds = Dataset.__new__(Dataset)
    # an experiment row names its sample; GSM2 has no enriched or screened record
    ds.__dict__.update(
        geo=None,
        project="SRP1",
        samples=records(
            [
                {"accession": "SRX1", "samples": ["S1"], "tissue": "raw liver"},
                {"accession": "SRX2", "samples": ["S2"], "tissue": "raw lung"},
            ]
        ),
        enriched=records([{"sample": "S1", "tissue": "liver"}]),
        single_cell=records([{"sample_accession": "S1", "cells": 10}]),
    )
    table = ds.sample_table.set_index("sample")
    assert list(table.index) == ["S1", "S2"]
    assert table.loc["S1", "submitted.tissue"] == "raw liver"
    assert table.loc["S1", "enriched.tissue"] == "liver"
    assert table.loc["S1", "pentimento.cells"] == 10
    assert (
        table.loc["S2"]
        .drop(["submitted.accession", "submitted.samples", "submitted.tissue"])
        .isna()
        .all()
    )


def test_gene_names_replace_the_identifiers_and_stay_unique():
    ad = pytest.importorskip("anndata")
    import numpy as np
    import pandas as pd

    from seqout.counts import _use_gene_names

    var = pd.DataFrame(
        {"gene_name": ["TP53", "TP53", ""]}, index=["ENSG1", "ENSG2", "ENSG3"]
    )
    adata = ad.AnnData(X=np.zeros((1, 3)), var=var)
    _use_gene_names(adata)
    assert list(adata.var_names) == ["TP53", "TP53-1", "ENSG3"]


def test_gene_names_default_true_and_cli_no_gene_names():
    import argparse
    import inspect

    from seqout.cli.counts import add_parser
    from seqout.counts import SeqoutCounts, pool_counts

    assert (
        inspect.signature(SeqoutCounts.anndata).parameters["gene_names"].default is True
    )
    assert (
        inspect.signature(SeqoutCounts.modalities).parameters["gene_names"].default
        is True
    )
    assert inspect.signature(pool_counts).parameters["gene_names"].default is True

    root = argparse.ArgumentParser()
    add_parser(root.add_subparsers())
    assert root.parse_args(["counts", "GSE1"]).gene_names is True
    assert root.parse_args(["counts", "GSE1", "--no-gene-names"]).gene_names is False
    assert root.parse_args(["counts", "GSE1", "--gene-names"]).gene_names is True


def test_neighbor_agreement_counts_only_the_other_batch():
    from seqout import neighbor_agreement

    neighbors = [[1], [0], [3], [2]]
    labels = ["T", "T", "B", None]
    assert neighbor_agreement(neighbors, labels)["labels"] == 1.0
    out = neighbor_agreement(neighbors, labels, batch=["a", "b", "a", "a"])
    # cells 0 and 1 are in different batches and agree; 2 and 3 share a batch
    assert out.to_dict() == {"other_batch": 0.5, "labels": 1.0}


def test_no_rows_to_parquet_is_refused_by_name(tmp_path):
    out = tmp_path / "t.parquet"
    with pytest.raises(SystemExit, match="no rows to write as Parquet"):
        save_rows([], out)
    assert not out.exists()


@pytest.mark.filterwarnings("error")
def test_neighbor_agreement_with_no_pair_to_count_is_nan_without_a_warning():
    import numpy as np

    from seqout import neighbor_agreement

    out = neighbor_agreement(np.array([[1], [0]]), ["T", "B"], batch=["a", "a"])
    assert out["other_batch"] == 0.0
    assert np.isnan(out["labels"])
