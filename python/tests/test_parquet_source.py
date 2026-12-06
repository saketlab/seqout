"""Parquet source resolution: --source (URL or dir) > env > persisted > default."""

import duckdb
import pytest

from seqout.cli import cli
from seqout.cli.cli import _is_url, _normalize_source, _resolve_parquet_source
from seqout.clients.parquet import SeqoutParquetClient
from seqout.constants import PARQUET_DUMP_BASE_URL


def test_is_url():
    assert _is_url("https://host/data")
    assert _is_url("http://host")
    assert not _is_url("/var/data/parquet")
    assert not _is_url("./data")


def test_normalize_url_strips_trailing_slash():
    assert _normalize_source("https://host/data/") == "https://host/data"


def test_normalize_local_is_absolute(tmp_path):
    assert _normalize_source(str(tmp_path)) == str(tmp_path.resolve())


def test_flag_beats_env(monkeypatch):
    monkeypatch.setenv("SEQOUT_PARQUET_SOURCE", "https://env/src")
    assert _resolve_parquet_source("https://flag/src/") == "https://flag/src"


def test_env_beats_persisted(monkeypatch):
    monkeypatch.setenv("SEQOUT_PARQUET_SOURCE", "https://env/src")
    monkeypatch.setattr(cli, "_load_parquet_source", lambda: "https://persisted/src")
    assert _resolve_parquet_source(None) == "https://env/src"


def test_persisted_beats_default(monkeypatch):
    monkeypatch.delenv("SEQOUT_PARQUET_SOURCE", raising=False)
    monkeypatch.setattr(cli, "_load_parquet_source", lambda: "https://persisted/src")
    assert _resolve_parquet_source(None) == "https://persisted/src"


def test_default_when_nothing_set(monkeypatch):
    monkeypatch.delenv("SEQOUT_PARQUET_SOURCE", raising=False)
    monkeypatch.setattr(cli, "_load_parquet_source", lambda: None)
    assert _resolve_parquet_source(None) == PARQUET_DUMP_BASE_URL


_EXPERIMENT_COLS = (
    "accession, title, design_description, library_layout, library_name, "
    "library_selection, library_source, library_strategy, samples, platform, "
    "instrument_model, submission"
)


def _write_experiments(path, columns):
    select = ", ".join(
        "'DRX1' AS accession"
        if c == "accession"
        else "'[\"DRS1\"]' AS samples"
        if c == "samples"
        else "'DRP1' AS study"
        if c == "study"
        else f"NULL::VARCHAR AS {c}"
        for c in columns
    )
    duckdb.connect().execute(f"COPY (SELECT {select}) TO '{path}' (FORMAT PARQUET)")


def test_only_a_table_absent_from_the_dump_reads_as_no_experiments(tmp_path):
    cols = [*_EXPERIMENT_COLS.split(", "), "study"]
    _write_experiments(tmp_path / "sra_experiments.parquet", cols)
    sq = SeqoutParquetClient()
    sq.set_source(tmp_path)
    # no dra_experiments.parquet: the SRA table answers
    assert [e.accession for e in sq.fetch_study_experiments("DRP1")] == ["DRX1"]

    _write_experiments(tmp_path / "dra_experiments.parquet", ["accession", "study"])
    with pytest.raises(duckdb.BinderException):
        sq.fetch_study_experiments("DRP1")


_SAMPLE_COLS = (
    "source_name", "sample_title", "sample_description", "organism",
    "organism_part", "cell_type", "genotype", "library_strategy",
    "library_source", "library_selection", "attributes_json",
)  # fmt: skip


def _write_samples(path, experiment, source_name):
    select = ", ".join(
        f"'{source_name}' AS source_name"
        if c == "source_name"
        else f"NULL::VARCHAR AS {c}"
        for c in _SAMPLE_COLS
    )
    duckdb.connect().execute(
        f"COPY (SELECT '{experiment}' AS experiment_accession, {select}) "
        f"TO '{path}' (FORMAT PARQUET)"
    )


def test_gea_samples_come_from_their_own_table(tmp_path):
    _write_samples(tmp_path / "arrayexpress_samples.parquet", "E-MTAB-1", "ae 1")
    _write_samples(tmp_path / "gea_samples.parquet", "E-GEAD-1", "gea 1")
    sq = SeqoutParquetClient()
    sq.set_source(tmp_path)
    assert [s.source_name for s in sq.fetch_samples("E-GEAD-1")] == ["gea 1"]
    assert [s.source_name for s in sq.fetch_samples("E-MTAB-1")] == ["ae 1"]


@pytest.mark.parametrize(
    ("source", "base"),
    [("https://mirror/dump/", "https://mirror/dump"), ("/local/dump", None)],
)
def test_the_dump_downloads_from_a_url_source(tmp_path, monkeypatch, source, base):
    sq = SeqoutParquetClient()
    sq.set_source(source)
    asked = {}
    monkeypatch.setattr(
        sq, "_download_many", lambda jobs, *_a, **_kw: asked.update(jobs)
    )
    sq.download_parquet_files(tmp_path, files=["geo_series"])
    # a local directory has nothing to download
    url = f"{base or PARQUET_DUMP_BASE_URL}/geo_series.parquet"
    assert asked == {url: tmp_path / "geo_series.parquet"}
