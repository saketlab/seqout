"""Supplementary-file grouping and count-matrix readers."""

import logging
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from seqout import counts as counts_module
from seqout.counts import SeqoutCounts, bind_counts, pool_counts
from seqout.counts_model import (
    CountMatrix,
    SuppFile,
    Unit,
    check_hdf5_complete,
    group,
    infer_kind,
)
from seqout.counts_names import Role, classify, group_key, is_filtered, is_fragments
from seqout.exception import SeqoutError

FTP = "https://ftp.ncbi.nlm.nih.gov/geo/samples/GSM8207nnn/GSM8207499/suppl"
_R_WITHOUT_PKGS = 42  # R is present and Seurat/SCE packages are absent
_TRIPLET_PARTS = ("matrix.mtx.gz", "barcodes.tsv.gz", "features.tsv.gz")


def _triplet(gsm: str, prefix: str) -> list[SuppFile]:
    return [
        SuppFile(f"{FTP}/{prefix}_{part}", classify(f"{prefix}_{part}"), gsm)
        for part in _TRIPLET_PARTS
    ]


def test_classify_roles():
    assert classify("GSM123_matrix.mtx.gz") is Role.Mtx
    assert classify("GSM123_barcodes.tsv.gz") is Role.Barcodes
    assert classify("GSM123_features.tsv.gz") is Role.Features
    assert classify("GSM123_genes.tsv.gz") is Role.Features
    assert classify("GSM123_filtered_feature_bc_matrix.h5") is Role.H5
    assert classify("GSE1_adata.h5ad.gz") is Role.H5ad
    assert classify("GSE1_seurat.rds.gz") is Role.Rds
    assert classify("GSE1_RAW.tar") is Role.Tar
    assert classify("GSE1_counts.csv.gz") is Role.Table
    assert classify("GSM1_atac_fragments.tsv.gz") is Role.Skip
    assert classify("GSM1_README.txt") is Role.Skip
    assert classify("GSM1_tissue_positions_list.csv.gz") is Role.Skip
    assert classify("GSM1.bam") is Role.Skip
    assert classify("GSM1_image.tif.gz") is Role.Skip
    assert classify("GSM1_scalefactors.json.gz") is Role.Skip


def test_sidecar_list_does_not_eat_real_counts_files():
    for name in (
        "GSM1.bwa_counts.tsv.gz",
        "GSM1_summary_counts.tsv",
        "GSM1.bedtools_counts.tsv",
        "GSE1_rawcounts.json.tsv",
    ):
        assert classify(name) is Role.Table, name


def test_group_key_unites_a_triplet():
    keys = {
        group_key(n)
        for n in (
            "GSM123_pbmc_matrix.mtx.gz",
            "GSM123_pbmc_barcodes.tsv.gz",
            "GSM123_pbmc_features.tsv.gz",
        )
    }
    assert keys == {"gsm123_pbmc"}


def test_group_key_prefers_cellranger_dir():
    assert (
        group_key("GSM123/filtered_feature_bc_matrix/matrix.mtx.gz")
        == "gsm123/filtered_feature_bc_matrix"
    )
    assert group_key("GSM123/raw_feature_bc_matrix/matrix.mtx.gz") != group_key(
        "GSM123/filtered_feature_bc_matrix/matrix.mtx.gz"
    )


def test_group_builds_one_unit_per_triplet():
    files = _triplet("GSM1", "GSM1_a") + _triplet("GSM2", "GSM2_b")
    units = group(files, "GSE1")
    assert [u.fmt for u in units] == ["10x_mtx", "10x_mtx"]
    assert {u.sample for u in units} == {"GSM1", "GSM2"}
    assert all(len(u.files) == len(_TRIPLET_PARTS) for u in units)


def test_group_drops_incomplete_triplet():
    files = _triplet("GSM1", "GSM1_a")[:2]
    assert group(files, "GSE1") == []


def test_group_prefers_structured_over_table_but_keeps_both():
    gsm = "GSM1"
    files = [
        *_triplet(gsm, "GSM1_filtered"),
        SuppFile(f"{FTP}/GSM1_counts.csv.gz", Role.Table, gsm),
    ]
    units = group(files, "GSE1")
    preferred = [u for u in units if u.preferred]
    assert [u.fmt for u in preferred] == ["10x_mtx"]
    assert {u.label for u in units} == {"GSM1:10x_mtx", "GSM1:table"}


def test_series_level_files_are_never_auto_selected():
    files = [
        *_triplet("GSM1", "GSM1_a"),
        SuppFile(f"{FTP}/GSE1_RAW.tar", Role.Tar, None),
        SuppFile(f"{FTP}/GSE1_counts.csv.gz", Role.Table, None),
    ]
    units = group(files, "GSE1")
    preferred = [u for u in units if u.preferred]
    assert [u.sample for u in preferred] == ["GSM1"]
    assert {u.label for u in units if not u.preferred} == {
        "GSE1_RAW.tar",
        "GSE1_counts.csv.gz",
    }


def test_series_level_file_is_selected_when_it_is_all_there_is():
    files = [SuppFile(f"{FTP}/GSE1_counts.csv.gz", Role.Table, None)]
    units = group(files, "GSE1")
    assert len(units) == 1
    assert units[0].preferred


def test_is_filtered():
    assert is_filtered("GSM1_filtered_feature_bc_matrix.h5")
    assert not is_filtered("GSM1_raw_feature_bc_matrix.h5")
    assert not is_filtered("GSM1_unfiltered_matrix.h5")


def test_infer_kind_from_barcodes():
    barcodes = ["AAACCTGAGAAACCAT-1", "AAACCTGAGAAACCGC-1"] * 300
    obs = pd.DataFrame(index=pd.Index(barcodes))
    kind, _ = infer_kind(obs)
    assert kind == "single_cell"


def test_infer_kind_bulk_from_gsm_labels():
    obs = pd.DataFrame(index=pd.Index([f"GSM{i}" for i in range(1000, 1012)]))
    kind, ev = infer_kind(obs)
    assert kind == "bulk"
    assert "GSM accessions" in ev[0]


def test_infer_kind_uses_series_sample_count():
    # Unlabeled columns below the series sample count are sample rows.
    obs = pd.DataFrame(index=pd.Index([f"SD{i:03d}" for i in range(68)]))
    assert infer_kind(obs, 87)[0] == "bulk"
    assert infer_kind(obs)[0] == "unknown"


def test_detects_truncated_hdf5(tmp_path):
    h5py = pytest.importorskip("h5py")
    import numpy as np

    p = tmp_path / "m.h5"
    with h5py.File(p, "w") as f:
        f["x"] = np.arange(100_000)
    check_hdf5_complete(p, "u")

    cut = tmp_path / "cut.h5"
    cut.write_bytes(p.read_bytes()[: p.stat().st_size // 2])
    with pytest.raises(OSError, match="truncated"):
        check_hdf5_complete(cut, "http://example/m.h5")


def test_non_hdf5_files_are_not_checked(tmp_path):
    p = tmp_path / "matrix.mtx"
    p.write_text("%%MatrixMarket matrix coordinate integer general\n3 2 1\n1 1 5\n")
    check_hdf5_complete(p, "u")


def test_infer_kind_is_honest_about_smartseq_plates():
    # Smart-seq-sized matrices remain unclassified.
    obs = pd.DataFrame(index=pd.Index([f"cell_{i}" for i in range(384)]))
    kind, ev = infer_kind(obs)
    assert kind == "unknown"
    assert any("Smart-seq" in e for e in ev)


def test_summary_reports_what_was_read():
    m = CountMatrix(
        X=np.zeros((3, 2)),
        obs=pd.DataFrame({"celltype": list("abc")}, index=pd.Index(list("xyz"))),
        var=pd.DataFrame(index=pd.Index(["g1", "g2"])),
        kind="single_cell",
        fmt="h5ad",
        accession="GSM1",
        source="GSM1_adata.h5ad",
        evidence=["h5ad file"],
        metadata_fields={"celltype": ["celltype"]},
    )
    s = m.summary
    assert (s["observations"], s["features"]) == m.shape
    assert s["sparse"] is False
    assert s["metadata_fields"] == "celltype"
    assert s.name == "GSM1"


def _matrix(x):
    return CountMatrix(
        X=x,
        obs=pd.DataFrame(index=pd.Index(["c1", "c2", "c3"])),
        var=pd.DataFrame(index=pd.Index(["g1", "g2"])),
        kind="single_cell",
        fmt="mtx",
    )


def test_orientation_properties_agree_with_shape():
    m = _matrix(np.arange(6).reshape(3, 2))

    assert m.cellxgene.shape == m.shape == (3, 2)
    assert m.genexcell.shape == (2, 3)
    assert m.cellxgene is m.X
    assert (m.genexcell == m.X.T).all()


def test_orientation_properties_keep_the_matrix_sparse():
    sparse = pytest.importorskip("scipy.sparse")
    m = _matrix(sparse.csr_matrix(np.arange(6).reshape(3, 2)))

    assert sparse.issparse(m.cellxgene)
    assert sparse.issparse(m.genexcell)
    assert m.genexcell.format == "csc"
    assert (m.genexcell.toarray() == m.cellxgene.toarray().T).all()


def test_snake_case_alias_is_the_same_object():
    from seqout import SeqoutCounts as Camel
    from seqout import seqout_counts

    assert seqout_counts is Camel is SeqoutCounts


def test_rejects_non_geo_accessions():
    with pytest.raises(ValueError, match="only GEO"):
        SeqoutCounts("SRP123456")
    with pytest.raises(ValueError, match="only one of"):
        SeqoutCounts("GSE1", gsm="GSM1")


@pytest.mark.network
def test_gsm_manifest_end_to_end():
    with SeqoutCounts(gsm="GSM8207499") as c:
        man = c.manifest()
    assert not man.empty
    assert man["format"].isin({"10x_mtx", "10x_h5"}).any()


def test_triplet_group_key_does_not_collide_on_missing_sample():
    # Preserve sample=None to keep unrelated series triplets separate.
    files = [
        SuppFile(f"{FTP}/GSE1_a_{part}", classify(part), None)
        for part in _TRIPLET_PARTS
    ] + [
        SuppFile(f"{FTP}/GSE1_b_{part}", classify(part), None)
        for part in _TRIPLET_PARTS
    ]
    units = group(files, "GSE1")
    assert len(units) == 2, [u.label for u in units]


def test_read_table_transposes_genes_by_samples(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "counts.csv"
    p.write_text("gene,S1,S2,S3\nA,1,2,3\nB,4,5,6\n")
    x, obs, var = read_table(p)
    assert list(obs.index) == ["S1", "S2", "S3"]
    assert list(var.index) == ["A", "B"]
    assert x.shape == (3, 2)
    assert x[0].tolist() == [1.0, 4.0]


CELLS = ["AAACCTGAGACTGGGT-2", "AAACCTGTCCCTAATT-2", "AAACCTGTCTGCAAGT-2"]


def test_read_table_keeps_a_cell_by_gene_table_the_way_it_is(tmp_path):
    # GSE125527: "cell-gene_UMI_table", barcodes down the side
    from seqout.counts_readers import read_table

    p = tmp_path / "GSM1_cell-gene_UMI_table.tsv"
    p.write_text(
        "cell_id\tNOC2L\tHES4\n"
        + "".join(f"{c}\t{i}\t{i + 3}\n" for i, c in enumerate(CELLS))
    )
    x, obs, var = read_table(p)
    assert list(obs.index) == CELLS
    assert list(var.index) == ["NOC2L", "HES4"]
    assert x.tolist() == [[0, 3], [1, 4], [2, 5]]


def test_read_table_takes_a_text_column_of_a_cell_table_as_cell_annotation(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "cells.csv"
    p.write_text(
        "cell,cluster,NOC2L,HES4\n"
        + "".join(f"{c},c{i},{i},{i}\n" for i, c in enumerate(CELLS))
    )
    x, obs, var = read_table(p)
    assert x.shape == (3, 2)
    assert obs["cluster"].tolist() == ["c0", "c1", "c2"]
    assert list(var.index) == ["NOC2L", "HES4"]


def test_read_table_still_transposes_when_the_barcodes_are_the_columns(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "counts.csv"
    p.write_text("gene," + ",".join(CELLS) + "\nNOC2L,1,2,3\nHES4,4,5,6\n")
    x, obs, _ = read_table(p)
    assert list(obs.index) == CELLS
    assert x.tolist() == [[1, 4], [2, 5], [3, 6]]


def test_gene_names_made_of_bases_are_not_mistaken_for_barcodes(tmp_path):
    # short symbols such as "CAT" and "TAGAP" never reach twelve bases
    from seqout.counts_readers import read_table

    p = tmp_path / "counts.csv"
    p.write_text("gene,S1,S2\nCAT,1,2\nGATA,3,4\nTAGAP,5,6\n")
    x, obs, _ = read_table(p)
    assert list(obs.index) == ["S1", "S2"]
    assert x.shape == (2, 3)


def test_read_table_drops_a_text_annotation_column(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "counts.tsv"
    p.write_text("gene_id\tsymbol\tS1\tS2\nENSG1\tACTB\t7\t8\n")
    x, obs, _ = read_table(p)
    assert list(obs.index) == ["S1", "S2"]
    assert x.shape == (2, 1)


def test_rejects_a_client_that_cannot_back_it():
    class FakeParquetClient:
        pass

    with pytest.raises(TypeError, match="fetch_geo_sample_detailed_metadata"):
        SeqoutCounts("GSE1", client=FakeParquetClient())


def test_pairs_a_triplet_whose_names_share_no_prefix():
    # GSE165686 names barcodes/features after the series and the matrix after an assay
    files = [
        SuppFile(f"{FTP}/GSE165686_barcodes.tsv.gz", Role.Barcodes, None),
        SuppFile(f"{FTP}/GSE165686_features.tsv.gz", Role.Features, None),
        SuppFile(f"{FTP}/GSE165686_yeastdropseq_dge.mtx.gz", Role.Mtx, None),
    ]
    units = group(files, "GSE165686")
    assert [u.fmt for u in units] == ["10x_mtx"]
    assert len(units[0].files) == len(_TRIPLET_PARTS)


def test_leftover_matrices_take_the_shared_name_files():
    # the read step compares the lengths of the name files with each matrix
    files = [
        SuppFile(f"{FTP}/GSE1_barcodes.tsv.gz", Role.Barcodes, None),
        SuppFile(f"{FTP}/GSE1_features.tsv.gz", Role.Features, None),
        SuppFile(f"{FTP}/GSE1_assayA_dge.mtx.gz", Role.Mtx, None),
        SuppFile(f"{FTP}/GSE1_assayB_dge.mtx.gz", Role.Mtx, None),
    ]
    units = group(files, "GSE1")
    assert [u.label for u in units] == [f.name for f in files[2:]]
    assert all(u.files[1:] == files[:2] for u in units)


def test_leftover_pairing_is_scoped_to_one_sample():
    files = [
        SuppFile(f"{FTP}/GSM1_barcodes.tsv.gz", Role.Barcodes, "GSM1"),
        SuppFile(f"{FTP}/GSM1_features.tsv.gz", Role.Features, "GSM1"),
        SuppFile(f"{FTP}/GSM2_thing_dge.mtx.gz", Role.Mtx, "GSM2"),
    ]
    assert group(files, "GSE1") == []


class _FakeFTP:
    """Minimal ftplib.FTP stand-in: serves `payload`, reports `reported` size."""

    def __init__(self, payload=b"hello", reported=None):
        self.payload = payload
        self.reported = len(payload) if reported is None else reported

    def size(self, _path):
        return self.reported

    def retrbinary(self, _cmd, callback, blocksize=8192, rest=None):
        self.rest = rest
        for i in range(rest or 0, len(self.payload), blocksize):
            callback(self.payload[i : i + blocksize])

    def quit(self):
        pass


def test_ftp_fetch_writes_only_on_a_complete_transfer(tmp_path, monkeypatch):
    from seqout import counts_ftp

    monkeypatch.setattr(counts_ftp, "_ftp_blocked", False)
    monkeypatch.setattr(counts_ftp, "_connect", lambda _h: _FakeFTP(b"abcdef"))
    dest = tmp_path / "m.mtx.gz"
    assert counts_ftp.fetch("ftp://host/path/m.mtx.gz", dest) is True
    assert dest.read_bytes() == b"abcdef"
    assert not list(tmp_path.glob("*.part"))


def test_ftp_short_transfer_falls_back_and_keeps_its_bytes(tmp_path, monkeypatch):
    from seqout import counts_ftp

    monkeypatch.setattr(counts_ftp, "_ftp_blocked", False)
    # FTP SIZE can exceed the transferred body length.
    monkeypatch.setattr(counts_ftp, "_connect", lambda _h: _FakeFTP(b"abcdef", 999))
    dest = tmp_path / "m.h5"
    assert counts_ftp.fetch("ftp://host/path/m.h5", dest) is False
    assert not dest.exists()
    # under the name the HTTPS downloader resumes from
    assert (tmp_path / "m.h5.part").read_bytes() == b"abcdef"


def test_ftp_resumes_the_bytes_an_earlier_run_left(tmp_path, monkeypatch):
    from seqout import counts_ftp

    monkeypatch.setattr(counts_ftp, "_ftp_blocked", False)
    ftp = _FakeFTP(b"abcdef")
    monkeypatch.setattr(counts_ftp, "_connect", lambda _h: ftp)
    dest = tmp_path / "m.h5"
    (tmp_path / "m.h5.part").write_bytes(b"abc")
    assert counts_ftp.fetch("ftp://host/path/m.h5", dest) is True
    assert ftp.rest == 3
    assert dest.read_bytes() == b"abcdef"


def test_ftp_takes_a_complete_part_without_fetching(tmp_path, monkeypatch):
    from seqout import counts_ftp

    monkeypatch.setattr(counts_ftp, "_ftp_blocked", False)
    ftp = _FakeFTP(b"abcdef")
    ftp.retrbinary = lambda *_a, **_kw: pytest.fail("nothing is left to fetch")
    monkeypatch.setattr(counts_ftp, "_connect", lambda _h: ftp)
    dest = tmp_path / "m.h5"
    (tmp_path / "m.h5.part").write_bytes(b"abcdef")
    assert counts_ftp.fetch("ftp://host/path/m.h5", dest) is True
    assert dest.read_bytes() == b"abcdef"


@pytest.mark.parametrize("reported", [3, None])
def test_ftp_starts_over_when_the_kept_bytes_cannot_be_this_file(
    tmp_path, monkeypatch, reported
):
    from seqout import counts_ftp

    monkeypatch.setattr(counts_ftp, "_ftp_blocked", False)
    ftp = _FakeFTP(b"abc")
    # longer than the file, or a server that does not answer SIZE
    ftp.size = lambda _p: reported
    monkeypatch.setattr(counts_ftp, "_connect", lambda _h: ftp)
    dest = tmp_path / "m.h5"
    (tmp_path / "m.h5.part").write_bytes(b"XXXXXXXX")
    assert counts_ftp.fetch("ftp://host/path/m.h5", dest) is True
    assert ftp.rest is None
    assert dest.read_bytes() == b"abc"


def test_intercepted_port_disables_ftp_for_the_rest_of_the_run(tmp_path, monkeypatch):
    import ftplib

    from seqout import counts_ftp

    monkeypatch.setattr(counts_ftp, "_ftp_blocked", False)
    calls = []

    def boom(_host):
        calls.append(1)
        # Squid intercepts port 21 and answers with an HTTP status line
        msg = "HTTP/1.1 403 Forbidden"
        raise ftplib.error_proto(msg)  # noqa: S321, fake error only, no FTP is opened

    monkeypatch.setattr(counts_ftp, "_connect", boom)
    for i in range(5):
        assert counts_ftp.fetch(f"ftp://host/p/f{i}", tmp_path / f"f{i}") is False
    # port interception performs one FTP probe for the run
    assert len(calls) == 1
    assert counts_ftp.ftp_unavailable()


def _write_r_objects(tmp_path):
    """Build real Seurat/SCE/dgCMatrix objects. Skip if R or Seurat is absent."""
    import shutil
    import subprocess

    rscript = shutil.which("Rscript")
    if rscript is None:
        pytest.skip("no Rscript on PATH")
    script = tmp_path / "make.R"
    script.write_text(f"""
        ok <- requireNamespace("Seurat", quietly=TRUE) &&
              requireNamespace("SingleCellExperiment", quietly=TRUE)
        if (!ok) quit(status=42)
        suppressPackageStartupMessages({{library(Seurat); library(Matrix)
            library(SingleCellExperiment)}})
        set.seed(1)
        m <- abs(Matrix::rsparsematrix(30, 8, density=0.4,
                                       rand.x=function(n) rpois(n, 5)))
        rownames(m) <- paste0("GENE", 1:30); colnames(m) <- paste0("CELL", 1:8)
        so <- Seurat::CreateSeuratObject(counts=m)
        so$condition <- rep(c("ctrl","treat"), 4)
        saveRDS(so, "{tmp_path.as_posix()}/seurat.rds")
        saveRDS(SingleCellExperiment(assays=list(counts=m),
                colData=DataFrame(condition=rep(c("ctrl","treat"), 4)),
                rowData=DataFrame(symbol=paste0("SYM", 1:30))),
                "{tmp_path.as_posix()}/sce.rds")
        saveRDS(m, "{tmp_path.as_posix()}/plain.rds")
        cat(sum(m))
    """)
    p = subprocess.run(  # noqa: S603, rscript path from shutil.which and script we wrote
        [rscript, "--vanilla", str(script)], capture_output=True, text=True, check=False
    )
    if p.returncode == _R_WITHOUT_PKGS:
        pytest.skip("R present but Seurat/SingleCellExperiment are not installed")
    assert p.returncode == 0, p.stderr
    return int(p.stdout.strip())


@pytest.mark.network  # system R required, excluded from plain CI
def test_reads_seurat_sce_and_plain_rds(tmp_path):
    from seqout.counts_rds import read_rds

    total = _write_r_objects(tmp_path)
    for name in ("seurat.rds", "sce.rds", "plain.rds"):
        x, obs, var = read_rds(tmp_path / name)
        assert x.shape == (8, 30), f"{name}: want cells x genes"
        assert hasattr(x, "nnz"), f"{name}: must stay sparse, never densified"
        assert x.sum() == total, f"{name}: counts must round-trip exactly"
        assert list(obs.index[:2]) == ["CELL1", "CELL2"]
        assert list(var.index[:2]) == ["GENE1", "GENE2"]


def test_unreadable_rds_names_both_ways_to_fix_it(tmp_path, monkeypatch):
    import shutil

    from seqout import counts_rds as cr

    monkeypatch.setattr(shutil, "which", lambda _: None)
    p = tmp_path / "x.rds"
    p.write_bytes(b"not really an rds")
    with pytest.raises(RuntimeError, match=r"counts.*extra|R on PATH"):
        cr.read_rds(p)


@pytest.mark.network  # system R required to build fixtures
def test_extracts_cell_and_gene_metadata_from_r_objects(tmp_path):
    from seqout.counts_rds import read_rds

    _write_r_objects(tmp_path)

    _, obs, _ = read_rds(tmp_path / "seurat.rds")
    assert "condition" in obs.columns, "Seurat meta.data must reach obs"
    assert list(obs["condition"].astype(str))[:2] == ["ctrl", "treat"]

    _, obs, var = read_rds(tmp_path / "sce.rds")
    assert "condition" in obs.columns, "SCE colData must reach obs"
    # SCE rowData can hide under rowRanges/elementMetadata
    assert "symbol" in var.columns, "SCE rowData must reach var"
    assert list(var["symbol"].astype(str))[:2] == ["SYM1", "SYM2"]


@pytest.mark.network  # system R required to build fixtures
def test_pure_python_and_r_rds_paths_agree(tmp_path):
    import numpy as np

    import seqout.counts_rds as cr

    _write_r_objects(tmp_path)
    for name in ("seurat.rds", "sce.rds", "plain.rds"):
        pure = cr._rds_via_rdata(tmp_path / name)
        if pure is None:
            pytest.skip("rdata not installed")
        original = cr._rds_via_rdata
        cr._rds_via_rdata = lambda *_: None
        try:
            viar = cr.read_rds(tmp_path / name)
        finally:
            cr._rds_via_rdata = original
        assert np.array_equal(pure[0].toarray(), viar[0].toarray()), name
        assert list(pure[1].index) == list(viar[1].index), name
        assert list(pure[2].index) == list(viar[2].index), name


def test_classifies_per_cell_annotation_as_metadata_not_counts():
    for name in (
        "GSE1_cell_metadata.csv.gz",
        "GSM1_meta_data.tsv",
        "GSE1_celltype_annotation.csv",
        "GSE1_obs.csv.gz",
    ):
        assert classify(name) is Role.Metadata, name
    # counts table names have priority over annotation hints
    assert classify("GSE1_counts.csv.gz") is Role.Table
    assert classify("GSM1_matrix.mtx.gz") is Role.Mtx


def test_metadata_attaches_to_units_instead_of_becoming_one():
    files = [
        *_triplet("GSM1", "GSM1_a"),
        SuppFile(f"{FTP}/GSM1_cell_metadata.csv.gz", Role.Metadata, "GSM1"),
    ]
    units = group(files, "GSE1")
    assert [u.fmt for u in units] == ["10x_mtx"], "metadata must not be its own unit"
    assert units[0].has_metadata
    assert [f.name for f in units[0].metadata_files] == ["GSM1_cell_metadata.csv.gz"]
    # metadata files stay in unit URL sets for download
    assert any("cell_metadata" in u for u in units[0].urls)


def test_series_level_metadata_reaches_every_sample():
    files = [
        *_triplet("GSM1", "GSM1_a"),
        *_triplet("GSM2", "GSM2_b"),
        SuppFile(f"{FTP}/GSE1_cell_metadata.csv.gz", Role.Metadata, None),
    ]
    units = group(files, "GSE1")
    assert {u.sample for u in units} == {"GSM1", "GSM2"}
    assert all(u.has_metadata for u in units), "one shared table describes both samples"


def test_rds_and_h5ad_report_metadata_without_a_sidecar():
    # RDS and h5ad containers embed per-cell annotation
    for role, fmt in ((Role.Rds, "rds"), (Role.H5ad, "h5ad")):
        u = group([SuppFile(f"{FTP}/GSE1_x.{fmt}", role, None)], "GSE1")[0]
        assert u.has_metadata, fmt
    u = group([SuppFile(f"{FTP}/GSE1_counts.csv.gz", Role.Table, None)], "GSE1")[0]
    assert not u.has_metadata


def test_describe_metadata_maps_columns_to_categories():
    from seqout.counts_io import describe_metadata

    got = describe_metadata(
        ["barcode", "cell_type", "disease_status", "donor_id", "age_years", "nUMI"]
    )
    assert got["celltype"] == ["cell_type"]
    assert got["condition"] == ["disease_status"]
    assert got["subject"] == ["donor_id"]
    assert got["age"] == ["age_years"]
    # token-aware matching keeps age separate from percentage
    assert "age" not in describe_metadata(["percentage_mito"])


def test_drops_header_rows_from_10x_label_files(tmp_path):
    import gzip as gz

    pytest.importorskip("scipy")
    from seqout.counts_readers import read_10x_mtx

    # GSE165686 label files include headers.
    (tmp_path / "matrix.mtx").write_text(
        "%%MatrixMarket matrix coordinate integer general\n3 2 3\n1 1 5\n2 2 7\n3 1 9\n"
    )
    with gz.open(tmp_path / "barcodes.tsv.gz", "wt") as f:
        f.write("barcode\nCELL1\nCELL2\n")
    with gz.open(tmp_path / "features.tsv.gz", "wt") as f:
        f.write("gene_id\tsymbol\nG1\tA\nG2\tB\nG3\tC\n")

    x, obs, var = read_10x_mtx(
        tmp_path / "matrix.mtx",
        tmp_path / "barcodes.tsv.gz",
        tmp_path / "features.tsv.gz",
    )
    assert x.shape == (2, 3)
    assert list(obs.index) == ["CELL1", "CELL2"], "header must not become a barcode"
    assert list(var.index) == ["G1", "G2", "G3"]
    assert x.sum() == 5 + 7 + 9


def test_a_cellranger_atac_triplet_groups_and_reads_its_peaks(tmp_path):
    pytest.importorskip("scipy")
    from seqout.counts_readers import read_10x_mtx

    names = ("GSM1_matrix.mtx.gz", "GSM1_barcodes.tsv.gz", "GSM1_peaks.bed.gz")
    files = [SuppFile(f"{FTP}/{n}", classify(n), "GSM1") for n in names]
    # a peak list with no matrix beside it makes no unit
    files.append(
        SuppFile(f"{FTP}/GSM2_peaks.bed.gz", classify("x_peaks.bed.gz"), "GSM2")
    )
    units = group(files, "GSE1", None)
    assert [(u.label, u.fmt, len(u.files)) for u in units] == [("GSM1", "10x_mtx", 3)]

    (tmp_path / "matrix.mtx").write_text(
        "%%MatrixMarket matrix coordinate integer general\n2 2 2\n1 1 5\n2 2 7\n"
    )
    (tmp_path / "barcodes.tsv").write_text("CELL1\nCELL2\n")
    (tmp_path / "peaks.bed").write_text("chr1\t100\t500\nchr2\t20\t90\n")
    x, _, var = read_10x_mtx(
        tmp_path / "matrix.mtx", tmp_path / "barcodes.tsv", tmp_path / "peaks.bed"
    )
    assert list(var.index) == ["chr1:100-500", "chr2:20-90"]
    assert x.sum() == 5 + 7


def test_a_protein_panel_is_a_feature_file_as_in_r():
    names = (
        "GSM1_ADT_matrix.mtx.gz",
        "GSM1_ADT_barcodes.tsv.gz",
        "GSM1_ADT_proteins.tsv.gz",
    )
    files = [SuppFile(f"{FTP}/{n}", classify(n), "GSM1") for n in names]
    assert [u.fmt for u in group(files, "GSE1", None)] == ["10x_mtx"]


def test_rna_inside_a_word_names_no_modality():
    from seqout.counts_names import modality_in

    assert modality_in("GSM1_external_ADT.h5") == "adt"
    assert modality_in("GSM1_maternal_ATAC.mtx.gz") == "atac"
    assert modality_in("GSM1_scRNAseq.h5") == "rna"
    assert modality_in("GSM1_microRNA.txt") == "rna"


def test_headerless_10x_label_files_are_untouched(tmp_path):
    pytest.importorskip("scipy")
    from seqout.counts_readers import read_10x_mtx

    (tmp_path / "matrix.mtx").write_text(
        "%%MatrixMarket matrix coordinate integer general\n2 2 2\n1 1 4\n2 2 6\n"
    )
    (tmp_path / "barcodes.tsv").write_text("CELL1\nCELL2\n")
    (tmp_path / "features.tsv").write_text("G1\nG2\n")
    x, obs, _ = read_10x_mtx(
        tmp_path / "matrix.mtx", tmp_path / "barcodes.tsv", tmp_path / "features.tsv"
    )
    assert x.shape == (2, 2)
    assert list(obs.index) == ["CELL1", "CELL2"]
    assert x.sum() == 4 + 6


def test_metadata_named_rds_is_annotation_not_counts():
    # these real GEO meta.data RDS names fail R counts export
    for name in (
        "GSE264648_metadata_astrocytes.rds",
        "GSE225663_mBAL.combined_meta.data.rds",
    ):
        assert classify(name) is Role.Metadata, name
    assert classify("GSE235191_All_Cells_Integrated.rds") is Role.Rds
    # h5ad carries counts alongside annotation.
    assert classify("GSE1_cell_metadata.h5ad") is Role.H5ad


def test_reads_10x_h5_without_an_explicit_shape_dataset(tmp_path):
    h5py = pytest.importorskip("h5py")
    import numpy as np

    from seqout.counts_readers import read_10x_h5

    # some GEO 10x h5 files omit /shape
    p = tmp_path / "m.h5"
    with h5py.File(p, "w") as f:
        g = f.create_group("matrix")
        g["data"] = np.array([1.0, 2.0, 3.0], dtype="f4")
        g["indices"] = np.array([0, 2, 1], dtype="i8")
        g["indptr"] = np.array([0, 2, 3], dtype="i8")
        g["barcodes"] = np.array([b"CELL1", b"CELL2"])
        feats = g.create_group("features")
        feats["id"] = np.array([b"G1", b"G2", b"G3"])
        feats["name"] = np.array([b"A", b"B", b"C"])

    x, obs, var = read_10x_h5(p)
    assert x.shape == (2, 3)
    assert list(obs.index) == ["CELL1", "CELL2"]
    assert list(var.index) == ["G1", "G2", "G3"]
    assert x.sum() == 1 + 2 + 3


def test_counts_words_win_over_annotation_words():
    assert classify("GSE264648_counts_all_celltype.rds.gz") is Role.Rds
    assert classify("GSE1_raw_umi_by_celltype.csv.gz") is Role.Table
    assert classify("GSE1_filtered_expr_annotation.tsv") is Role.Table
    assert classify("GSE1_celltype_annotation.csv") is Role.Metadata
    assert classify("GSE1_cell_metadata.rds") is Role.Metadata


class _FakeResponse:
    """Minimal requests.Response stand-in for the download path."""

    def __init__(self, body, headers, status=200):
        self._body = body
        self.headers = headers
        self.status_code = status

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]

    def close(self):
        pass


def test_download_accepts_a_transport_compressed_body(tmp_path, monkeypatch):
    """
    NCBI serves some .rds/.gz with Content-Encoding: gzip and a compressed
    Content-Length. requests decompresses transparently, so the bytes on disk
    exceed the header. Skip the encoded-size check.
    """
    from seqout import helpers

    body = b"RDX3\nX\n" + b"payload" * 500

    def fake_get(url, headers=None, **_kw):
        assert headers["Accept-Encoding"] == "identity", "must ask for raw bytes"
        return _FakeResponse(
            body, {"Content-Length": "17", "Content-Encoding": "x-gzip"}
        )

    monkeypatch.setattr(helpers._session, "get", fake_get)
    dest = tmp_path / "x.rds"
    helpers._download_file(
        "http://example/x.rds",
        dest,
        chunk_size=64,
        num_retries=1,
        timeout=5,
        max_wait=1,
        with_pbar=False,
    )
    assert dest.read_bytes() == body


def test_download_still_checks_size_when_not_encoded(tmp_path, monkeypatch):
    from seqout import helpers

    def fake_get(url, headers=None, **_kw):
        # HTTP Content-Length can exceed the transferred body length.
        return _FakeResponse(b"0123456789", {"Content-Length": "999"})

    monkeypatch.setattr(helpers._session, "get", fake_get)
    with pytest.raises(OSError, match="expected 999"):
        helpers._download_file(
            "http://example/x.bin",
            tmp_path / "x.bin",
            chunk_size=64,
            num_retries=1,
            timeout=5,
            max_wait=1,
            with_pbar=False,
        )


def test_10x_h5_ignores_root_level_datasets(tmp_path):
    h5py = pytest.importorskip("h5py")
    import numpy as np

    from seqout.counts_readers import read_10x_h5

    # root datasets can sort before CellRanger v2 per-genome groups
    p = tmp_path / "m.h5"
    with h5py.File(p, "w") as f:
        f["attrs_note"] = np.array([1, 2, 3])
        g = f.create_group("hg19")  # CellRanger v2 per-genome layout
        g["data"] = np.array([4.0, 5.0], dtype="f4")
        g["indices"] = np.array([0, 1], dtype="i8")
        g["indptr"] = np.array([0, 1, 2], dtype="i8")
        g["shape"] = np.array([2, 2], dtype="i8")
        g["barcodes"] = np.array([b"CELL1", b"CELL2"])
        g["genes"] = np.array([b"G1", b"G2"])

    x, obs, _ = read_10x_h5(p)
    assert x.shape == (2, 2)
    assert list(obs.index) == ["CELL1", "CELL2"]
    assert x.sum() == 4 + 5


def test_qualifier_words_do_not_make_a_file_look_like_counts():
    # raw, filtered, normalized and seurat appear in counts and metadata names alike
    for name in (
        "GSE164378_sc.meta.data_3P.csv.gz",
        "GSE1_seurat_metadata.tsv.gz",
        "GSE1_filtered_cell_metadata.csv",
        "GSE1_raw_cell_annotations.csv",
        "GSE1_normalized_cell_metadata.csv",
    ):
        assert classify(name) is Role.Metadata, name
    for name in (
        "GSE264648_counts_all_celltype.rds.gz",
        "GSE1_raw_umi_matrix.csv.gz",
        "GSE1_filtered_expr_annotation.tsv",
    ):
        assert classify(name) in (Role.Table, Role.Rds), name


def test_gene_expression_beats_an_antibody_panel():
    # CITE-seq ADT files can sort before RNA files and carry antibody features
    files = [
        SuppFile(f"{FTP}/GSM1_adt_C001.h5ad", Role.H5ad, "GSM1"),
        SuppFile(f"{FTP}/GSM1_rna_C001.h5ad", Role.H5ad, "GSM1"),
    ]
    units = group(files, "GSE1")
    preferred = [u for u in units if u.preferred]
    assert len(preferred) == 1
    assert "rna" in preferred[0].files[0].name
    assert len(units) == len(files)


def test_assay_selects_among_a_samples_modalities():
    from seqout.counts_model import modality_of

    files = [
        SuppFile(f"{FTP}/GSM1_adt_C001.h5ad", Role.H5ad, "GSM1"),
        SuppFile(f"{FTP}/GSM1_rna_C001.h5ad", Role.H5ad, "GSM1"),
    ]
    assert [modality_of(u) for u in group(list(files), "GSE1")] == ["adt", "rna"]

    rna = [u for u in group(list(files), "GSE1") if u.preferred]
    assert modality_of(rna[0]) == "rna", "rna is the default"

    adt = [u for u in group(list(files), "GSE1", assay="adt") if u.preferred]
    assert modality_of(adt[0]) == "adt", "an explicit assay wins"


def test_same_format_units_get_distinct_labels():
    files = [
        SuppFile(f"{FTP}/GSM1_adt_C001.h5ad", Role.H5ad, "GSM1"),
        SuppFile(f"{FTP}/GSM1_rna_C001.h5ad", Role.H5ad, "GSM1"),
    ]
    labels = [u.label for u in group(files, "GSE1")]
    assert len(set(labels)) == len(labels), labels


def test_progress_can_be_silenced(tmp_path):
    # progress=False has to reach the downloader itself
    seen = {}

    class _Client:
        def fetch_geo_sample_detailed_metadata(self, _a):
            msg = "not reached"
            raise AssertionError(msg)

        def download_files(self, urls, out_dir, **kw):
            seen["with_pbar"] = kw["with_pbar"]
            for u in urls:
                (out_dir / u.rsplit("/", 1)[-1]).write_text("x")

    for constructed, per_call, expected in [
        (True, None, True),
        (False, None, False),
        (True, False, False),
        (False, True, True),
    ]:
        c = SeqoutCounts(
            "GSE1", client=_Client(), cache_dir=tmp_path / "c", progress=constructed
        )
        seen.clear()
        c._fetch([f"{FTP}/f_{constructed}_{per_call}.tsv"], progress=per_call)
        assert seen["with_pbar"] is expected, (constructed, per_call)


class _Chan:
    def __init__(self, characteristics):
        self.characteristics = characteristics


class _Samp:
    def __init__(self, accession, title, characteristics=None, **flat):
        self.accession = accession
        self.title = title
        self.channels = [_Chan(characteristics)] if characteristics is not None else []
        for k, v in flat.items():
            setattr(self, k, v)


def test_sample_frame_handles_both_backend_shapes():
    from seqout.utils import sample_frame

    # API, parquet and ArrayExpress samples expose characteristics in different shapes
    frame = sample_frame(
        [
            _Samp("GSM1", "a", {"tissue": "PBMC", "age": "45"}),
            _Samp("GSM2", "b", [{"@tag": "tissue", "#text": "liver"}]),
            _Samp("E-MTAB-1", "c", None, source_name="blood", organism="Homo sapiens"),
        ]
    )
    assert list(frame.index) == ["GSM1", "GSM2", "E-MTAB-1"]
    assert frame.loc["GSM1", "tissue"] == "PBMC"
    assert frame.loc["GSM2", "tissue"] == "liver"
    assert frame.loc["E-MTAB-1", "source_name"] == "blood"


def test_sample_frame_is_empty_not_broken_for_no_samples():
    from seqout.utils import sample_frame

    assert sample_frame([]).empty


def _cm(cells, genes, values):
    import numpy as np
    import pandas as pd

    from seqout.counts_model import CountMatrix

    return CountMatrix(
        X=np.asarray(values, dtype=float),
        obs=pd.DataFrame(index=pd.Index(cells)),
        var=pd.DataFrame(index=pd.Index(genes)),
        kind="single_cell",
        fmt="10x_h5",
    )


def test_bind_counts_keeps_shared_genes_and_labels():
    import pytest

    pytest.importorskip("anndata")
    from seqout import bind_counts

    a = _cm(["c1", "c2"], ["A", "B"], [[1, 2], [3, 4]])
    b = _cm(["c1", "c2"], ["B", "C"], [[5, 6], [7, 8]])
    out = bind_counts({"s1": a, "s2": b})

    assert list(out.var_names) == ["B"]
    assert out.n_obs == 4
    assert list(out.obs["sample"]) == ["s1", "s1", "s2", "s2"]
    assert list(out.obs_names) == ["c1-s1", "c2-s1", "c1-s2", "c2-s2"]


def test_bind_counts_max_cells_is_reproducible():
    import pytest

    pytest.importorskip("anndata")
    from seqout import bind_counts

    a = _cm([f"c{i}" for i in range(10)], ["A"], [[i] for i in range(10)])
    b = _cm([f"d{i}" for i in range(10)], ["A"], [[i] for i in range(10)])
    first = bind_counts({"s1": a, "s2": b}, max_cells=3, seed=0)
    again = bind_counts({"s1": a, "s2": b}, max_cells=3, seed=0)

    assert first.n_obs == 6
    assert list(first.obs_names) == list(again.obs_names)


def test_bind_counts_refuses_disjoint_features():
    pytest.importorskip("anndata")

    from seqout import bind_counts

    a = _cm(["c1"], ["A"], [[1]])
    b = _cm(["c1"], ["Z"], [[1]])
    with pytest.raises(ValueError, match="share no features"):
        bind_counts([a, b])


def test_quick_annotation_labels_each_cluster_by_its_markers():
    from seqout import quick_annotation

    # cells 0,1 express NEU and cells 2,3 express MIC
    m = _cm(
        ["c0", "c1", "c2", "c3"],
        ["NEU", "MIC"],
        [[10, 0], [12, 0], [0, 11], [0, 9]],
    )
    labels = quick_annotation(
        m, ["a", "a", "b", "b"], {"neuron": ["NEU"], "microglia": ["MIC"]}
    )

    assert labels["a"] == "neuron"
    assert labels["b"] == "microglia"
    assert labels.attrs["scores"].shape == (2, 2)


def test_quick_annotation_drops_absent_marker_sets():
    import pytest

    from seqout import quick_annotation

    m = _cm(["c0", "c1"], ["NEU"], [[5], [6]])
    labels = quick_annotation(m, ["a", "b"], {"neuron": ["NEU"], "ghost": ["NOPE"]})
    assert set(labels) == {"neuron"}

    with pytest.raises(ValueError, match="none of the marker genes"):
        quick_annotation(m, ["a", "b"], {"ghost": ["NOPE"]})

    with pytest.raises(ValueError, match="clusters has 1 entries"):
        quick_annotation(m, ["a"], {"neuron": ["NEU"]})


def test_read_table_keeps_a_gene_length_column_out_of_obs(tmp_path):
    from seqout.counts_readers import read_table

    # the per-sample bulk shape GEO ships: gene id, Length, one count column
    p = tmp_path / "GSM1_counts.txt"
    p.write_text("EntrezID\tLength\tS1\n497097\t3634\t438\n100503874\t3259\t1\n")
    x, obs, var = read_table(p)
    assert list(obs.index) == ["S1"]
    assert list(var.index) == [497097, 100503874]
    assert list(var.columns) == ["Length"]
    assert x.shape == (1, 2)
    assert x[0].tolist() == [438.0, 1.0]


def test_read_table_errors_when_only_annotation_is_left(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "ann.csv"
    p.write_text("gene,symbol,length\nENSG1,ACTB,3634\n")
    with pytest.raises(ValueError, match="read as an empty matrix"):
        read_table(p)


def test_samples_ignores_the_cell_count_filter_for_a_bulk_study():
    """Bulk samples record no cell count, so the single-cell default drops them."""
    rows = pd.DataFrame([{"sample": "GSM1", "tissue": "liver"}])

    class Fake:
        def __init__(self):
            self.calls = []

        def fetch_geo_sample_detailed_metadata(self, _):  # only the capability check
            raise NotImplementedError

        def sample_search(self, **kw):
            self.calls.append(kw["min_cell_count"])
            return SimpleNamespace(
                to_df=lambda: rows if kw["min_cell_count"] is None else rows.iloc[:0]
            )

    client = Fake()
    c = SeqoutCounts("GSE1", client=client)
    c._files = [SuppFile(f"{FTP}/GSM1_counts.csv.gz", Role.Table, "GSM1")]
    out = c.samples()
    assert client.calls == [1, None]
    assert out["sample"].tolist() == ["GSM1"]


def test_read_table_reads_a_headerless_htseq_file(tmp_path):
    from seqout.counts_readers import read_table

    # htseq-count output: no header, gene/count pairs, summary rows at the end
    p = tmp_path / "GSM1_liver.counts.txt"
    p.write_text("ENSG1\t5\nENSG2\t7\n__no_feature\t99\n__alignment_not_unique\t3\n")
    x, obs, var = read_table(p)
    assert list(obs.index) == ["GSM1_liver"]
    assert list(var.index) == ["ENSG1", "ENSG2"]
    assert x.shape == (1, 2)
    assert x[0].tolist() == [5.0, 7.0]


def test_read_table_drops_star_summary_rows(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "GSM1_ReadsPerGene.out.tab"
    p.write_text("N_unmapped\t9\nN_multimapping\t8\nENSG1\t5\nENSG2\t7\n")
    x, _, var = read_table(p)
    assert list(var.index) == ["ENSG1", "ENSG2"]
    assert x[0].tolist() == [5.0, 7.0]


def test_txt_triplet_spelling_groups_as_one_unit():
    # GSE165659 uses .txt for triplet labels.
    for name in ("GSM1_x_features.txt.gz", "GSM1_x_genes.txt"):
        assert classify(name) is Role.Features, name
    assert classify("GSM1_x_barcodes.txt.gz") is Role.Barcodes
    # a series-level consensus peak list stays a table of its own
    assert classify("GSE1_atac_consensus_peaks.txt.gz") is Role.Table

    files = [
        SuppFile(f"{FTP}/GSM1_x_{part}", classify(f"GSM1_x_{part}"), "GSM1")
        for part in ("barcodes.txt.gz", "features.txt.gz", "matrix.mtx.gz")
    ]
    units = group(files, "GSE1")
    assert [u.fmt for u in units] == ["10x_mtx"]
    assert len(units[0].files) == 3
    # A shared key groups the triplet by name.
    assert len({group_key(f.name) for f in files}) == 1


def _tiny(genes, n_obs=2):
    x = np.ones((n_obs, len(genes)), dtype=np.float32)
    return CountMatrix(
        X=x,
        obs=pd.DataFrame(index=[f"c{i}" for i in range(n_obs)]),
        var=pd.DataFrame(index=list(genes)),
        kind="single_cell",
        fmt="table",
    )


def test_bind_counts_warns_when_feature_sets_differ(caplog):
    pytest.importorskip("anndata")
    mats = {"A": _tiny(["g1", "g2", "g3"]), "B": _tiny(["g1", "g2"])}
    with caplog.at_level(logging.WARNING, logger="seqout.counts"):
        out = bind_counts(mats)
    assert out.n_vars == 2
    assert "do not share a feature space" in caplog.text
    assert "A loses 1" in caplog.text


def test_bind_counts_strict_raises_on_differing_features():
    pytest.importorskip("anndata")
    mats = {"A": _tiny(["g1", "g2", "g3"]), "B": _tiny(["g1", "g2"])}
    with pytest.raises(ValueError, match="do not share a feature space"):
        bind_counts(mats, strict=True)


def test_bind_counts_is_quiet_when_features_match(caplog):
    pytest.importorskip("anndata")
    mats = {"A": _tiny(["g1", "g2"]), "B": _tiny(["g1", "g2"])}
    with caplog.at_level(logging.WARNING, logger="seqout.counts"):
        out = bind_counts(mats, strict=True)
    assert out.n_vars == 2
    assert "feature space" not in caplog.text


def test_bind_counts_outer_keeps_the_union_and_fills_zero(caplog):
    pytest.importorskip("anndata")
    mats = {"A": _tiny(["g1", "g2"]), "B": _tiny(["g2", "g3"])}
    with caplog.at_level(logging.WARNING, logger="seqout.counts"):
        out = bind_counts(mats, join="outer")
    assert list(out.var_names) == ["g1", "g2", "g3"]
    assert out.n_obs == 4
    # no drops, no warning
    assert "feature space" not in caplog.text
    frame = pd.DataFrame(out.X, index=out.obs_names, columns=out.var_names)
    assert frame.loc["c0-A", "g3"] == 0
    assert frame.loc["c0-B", "g1"] == 0
    assert frame.loc["c0-A", "g1"] == 1


def test_bind_counts_outer_binds_matrices_with_no_shared_features():
    pytest.importorskip("anndata")
    mats = {"A": _tiny(["g1"]), "B": _tiny(["g2"])}
    with pytest.raises(ValueError, match='join="outer"'):
        bind_counts(mats)
    assert list(bind_counts(mats, join="outer").var_names) == ["g1", "g2"]


def test_bind_counts_rejects_an_unknown_join():
    with pytest.raises(ValueError, match="join must be"):
        bind_counts({"A": _tiny(["g1"])}, join="left")


def test_bind_counts_outer_stays_dense_when_small():
    pytest.importorskip("anndata")
    out = bind_counts(
        {"A": _tiny(["g1", "g2"]), "B": _tiny(["g2", "g3"])}, join="outer"
    )
    assert not hasattr(out.X, "nnz")


def test_bind_counts_outer_goes_sparse_rather_than_allocating_a_huge_dense_block():
    pytest.importorskip("anndata")
    pytest.importorskip("scipy")
    # Disjoint dense units make the union exceed the dense limit.
    mats = {
        f"U{k}": _tiny([f"u{k}_g{i}" for i in range(3000)], n_obs=40) for k in range(25)
    }
    out = bind_counts(mats, join="outer")
    assert out.shape == (1000, 75000)
    assert hasattr(out.X, "nnz")


def test_bind_counts_dense_and_sparse_inputs_mix():
    pytest.importorskip("anndata")
    sparse = pytest.importorskip("scipy.sparse")
    dense = _tiny(["g1", "g2", "g3"])
    spar = _tiny(["g2", "g3", "g4"])
    spar.X = sparse.csr_matrix(spar.X)
    out = bind_counts({"A": dense, "B": spar}, join="outer")
    assert list(out.var_names) == ["g1", "g2", "g3", "g4"]
    assert out.n_obs == 4


def test_read_table_keeps_a_late_gc_column_as_a_sample(tmp_path):
    from seqout.counts_readers import read_table

    # GC is a real sample name in immunology submissions. Only the leading
    # featureCounts block can claim it as annotation
    p = tmp_path / "counts.csv"
    p.write_text("gene,Length,WT,GC\nENSG1,3634,5,7\nENSG2,900,1,2\n")
    x, obs, var = read_table(p)
    assert list(obs.index) == ["WT", "GC"]
    assert list(var.columns) == ["Length"]
    assert x.shape == (2, 2)


def test_reads_the_lzf_h5ad_the_r_client_needs_a_plugin_for():
    pytest.importorskip("anndata")
    from seqout.counts_readers import read_h5ad

    fixture = Path(__file__).parents[2] / "R/tests/testthat/fixtures/lzf.h5ad"
    if not fixture.exists():
        pytest.skip("R client not checked out")
    adata = read_h5ad(fixture)
    assert adata.shape == (40, 30)
    assert adata.X.sum() == 600
    assert list(adata.obs_names[:2]) == ["cell0", "cell1"]


def test_fragments_names_match_the_r_client():
    for name in (
        "GSM1_fragments.tsv.gz",
        "GSM1_atac_fragments.tsv.gz",
        "X061_perm-cells_ds125M_filtered-fragments.tsv.gz",
        "GSM4156590_GM12878.rep1.atac.fragments.bed.gz",
        "GSM1_fragments.tsv",
    ):
        assert is_fragments(name), name
        assert classify(name) is Role.Skip, name
    for name in (
        "GSM1_fragments.tsv.gz.tbi",
        "GSM1_per_barcode_metrics.csv.gz",
        "GSM1_matrix.mtx.gz",
        "fragments_summary.pdf",
    ):
        assert not is_fragments(name), name


def test_fragments_lists_without_downloading():
    c = SeqoutCounts("GSE1")
    c._files = [
        SuppFile(f"{FTP}/GSM2_atac_fragments.tsv.gz", Role.Skip, "GSM2"),
        SuppFile(f"{FTP}/GSM2_atac_fragments.tsv.gz.tbi", Role.Skip, "GSM2"),
        SuppFile(f"{FTP}/GSM1_fragments.tsv.gz", Role.Skip, "GSM1"),
        *_triplet("GSM1", "GSM1"),
    ]
    frags = c.fragments()
    assert list(frags.columns) == ["sample", "file", "url", "indexed", "path"]
    assert list(frags["sample"]) == ["GSM1", "GSM2"]
    assert list(frags["indexed"]) == [False, True]
    assert frags["path"].isna().all()
    assert list(c.fragments("gsm2")["file"]) == ["GSM2_atac_fragments.tsv.gz"]
    assert c.fragments("GSM9").empty


def test_fragments_download_brings_the_deposited_index(monkeypatch, tmp_path):
    c = SeqoutCounts("GSE1")
    c._files = [
        SuppFile(f"{FTP}/GSM2_atac_fragments.tsv.gz", Role.Skip, "GSM2"),
        SuppFile(f"{FTP}/GSM2_atac_fragments.tsv.gz.tbi", Role.Skip, "GSM2"),
        SuppFile(f"{FTP}/GSM1_fragments.tsv.gz", Role.Skip, "GSM1"),
    ]
    asked = []

    def fetch(urls, **_kw):
        asked.extend(urls)
        return [tmp_path / u.rsplit("/", 1)[-1] for u in urls]

    monkeypatch.setattr(c, "_fetch", fetch)
    frags = c.fragments(download=True)
    assert [u.rsplit("/", 1)[-1] for u in asked] == [
        "GSM1_fragments.tsv.gz",
        "GSM2_atac_fragments.tsv.gz",
        "GSM2_atac_fragments.tsv.gz.tbi",
    ]
    assert [p.name for p in frags["path"]] == [
        "GSM1_fragments.tsv.gz",
        "GSM2_atac_fragments.tsv.gz",
    ]


def test_read_table_skips_the_remarks_a_pipeline_writes_first(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "counts.txt"
    p.write_text(
        "# Program:featureCounts v2.0.1; Command:featureCounts -a x.gtf\n"
        "Geneid\tLength\tS1\tS2\nG1\t100\t5\t0\nG2\t200\t1\t3\n"
    )
    x, obs, var = read_table(p)
    assert list(obs.index) == ["S1", "S2"]
    assert list(var.index) == ["G1", "G2"]
    assert x.tolist() == [[5, 1], [0, 3]]


def test_read_table_keeps_a_header_that_starts_with_a_hash(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "counts.txt"
    p.write_text("## made by hand\n#gene\tS1\tS2\nG1\t5\t0\nG2\t1\t3\n")
    _, obs, var = read_table(p)
    assert list(obs.index) == ["S1", "S2"]
    assert list(var.index) == ["G1", "G2"]


def test_read_table_reads_rhapsody_cells_from_rows(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "GSM1_DBEC_MolsPerCell.csv"
    p.write_text(
        "####\n## BD Rhapsody\n####\nCell_Index,AIM2,BAX\n7980333,0,9\n42,3,1\n"
    )
    x, obs, var = read_table(p)
    assert list(obs.index) == ["7980333", "42"]
    assert list(var.index) == ["AIM2", "BAX"]
    assert x.tolist() == [[0, 9], [3, 1]]


def test_read_table_refuses_a_matrix_market_file(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "GSE1_counts.txt"
    p.write_text("%%MatrixMarket matrix coordinate integer general\n2 2 1\n1 1 5\n")
    with pytest.raises(ValueError, match="MatrixMarket"):
        read_table(p)


def test_unnamed_r_axes_take_their_names_from_the_annotation():
    # DropletUtils::read10xCounts(): barcodes in colData, ids in rowData
    from seqout.counts_rds import _axis_names

    barcodes = pd.Series(["AAAC-1", "AAAG-1"])
    assert _axis_names(None, 1, (), "cells", 2, "cell", barcodes) == [
        "AAAC-1",
        "AAAG-1",
    ]
    # a barcode that repeats across libraries names no cell
    repeated = pd.Series(["AAAC-1", "AAAC-1"])
    assert _axis_names(None, 1, (), "cells", 2, "cell", repeated) == ["cell1", "cell2"]
    assert _axis_names(None, 1, (), "cells", 2, "cell", None) == ["cell1", "cell2"]


def test_metada_and_batch_names():
    from seqout.counts_names import is_loose_annotation

    assert classify("GSM3741010_metada.tsv.gz") is Role.Metadata
    assert is_loose_annotation("GSE165080_cell_batch.tsv.gz")
    assert not is_loose_annotation("GSE1_batch_counts.tsv.gz")


def test_a_seurat_v5_assay_split_by_sample_reads_as_one_matrix(tmp_path):
    import shutil

    pytest.importorskip("rdata")
    pytest.importorskip("scipy")
    from seqout.counts_rds import read_rds

    # layers counts.a, counts.b, counts.c. R's test-counts-rds.R reads it too
    fixture = Path(__file__).parents[2] / "R/tests/testthat/fixtures/seurat5-split.rds"
    if not fixture.exists():
        pytest.skip("shared R fixtures are not in this checkout")
    x, obs, var = read_rds(shutil.copy(fixture, tmp_path / "split.rds"))
    assert list(obs.index) == ["c1", "c2", "c3", "c4", "c5"]
    assert list(var.index) == ["G1", "G2", "G3", "G4"]
    assert [str(v) for v in obs["type"]] == list("ABCDE")
    assert [str(v) for v in obs["sample"]] == ["a", "b", "a", "b", "c"]
    assert x.toarray().tolist() == [
        [1, 0, 2, 0],
        [0, 3, 0, 4],
        [5, 0, 0, 6],
        [0, 7, 8, 0],
        [9, 0, 0, 1],
    ]


def test_read_table_drops_the_column_a_trailing_delimiter_makes(tmp_path):
    from seqout.counts_readers import read_table

    p = tmp_path / "counts.csv"
    p.write_text("gene,S1,S2,\nA,1,2,\nB,3,4,\n")
    x, obs, var = read_table(p)
    assert list(obs.index) == ["S1", "S2"]
    assert list(var.index) == ["A", "B"]
    assert x.tolist() == [[1, 3], [2, 4]]


def test_pure_python_rdata_reads_workspaces_s4_variants_and_compressions(
    tmp_path, monkeypatch
):
    """Pure-Python rdata reads .RData/.rda, dgT/dgR/ngC/dge, DGEList, EList, bz2/xz."""
    import bz2
    import gzip
    import lzma
    import shutil
    import subprocess

    pytest.importorskip("rdata")
    pytest.importorskip("scipy")
    from seqout import counts_rds as cr
    from seqout.counts_meta import read_sidecar

    rscript = shutil.which("Rscript")
    if rscript is None:
        pytest.skip("Rscript needed once to serialize synthetic R test fixtures")

    script = tmp_path / "build_r_fixtures.R"
    script.write_text(f"""
        suppressPackageStartupMessages(library(Matrix))
        dense <- matrix(c(10, 0, 3, 4, 5, 6), nrow=3, ncol=2,
                        dimnames=list(c("G1", "G2", "G3"), c("S1", "S2")))
        samples_df <- data.frame(condition=c("ctrl", "treat"), batch=c("b1", "b2"),
                                 row.names=c("S1", "S2"))
        save(dense, samples_df, file="{tmp_path.as_posix()}/workspace.RData")

        dgt <- as(Matrix(dense, sparse=TRUE), "TsparseMatrix")
        saveRDS(dgt, "{tmp_path.as_posix()}/dgt.rds")
        dgr <- as(Matrix(dense, sparse=TRUE), "RsparseMatrix")
        saveRDS(dgr, "{tmp_path.as_posix()}/dgr.rds")
        ngc <- as(dense > 0, "nsparseMatrix")
        saveRDS(ngc, "{tmp_path.as_posix()}/ngc.rds")
        dge <- Matrix(dense, sparse=FALSE)
        saveRDS(dge, "{tmp_path.as_posix()}/dge.rds")

        dgelist <- structure(
          list(
            counts = dense,
            samples = samples_df,
            genes = data.frame(symbol=c("A", "B", "C"), row.names=c("G1", "G2", "G3"))
          ),
          class = "DGEList"
        )
        save(dgelist, file="{tmp_path.as_posix()}/dgelist.RData")

        elist <- structure(
          list(E = dense, targets = samples_df),
          class = "EList"
        )
        saveRDS(elist, "{tmp_path.as_posix()}/elist.rds")

        df_counts <- data.frame(
          gene_id = c("G1", "G2", "G3"),
          symbol = c("A", "B", "C"),
          S1 = c(10, 0, 3),
          S2 = c(4, 5, 6)
        )
        saveRDS(df_counts, "{tmp_path.as_posix()}/df_counts.rds")

        meta_only <- data.frame(
          barcode = c("AAACCTGAGAAACCAT-1", "AAACCTGAGAAACCGC-1"),
          cell_type = c("T_cell", "B_cell")
        )
        save(meta_only, file="{tmp_path.as_posix()}/cell_meta.RData")
    """)
    res = subprocess.run(  # noqa: S603
        [rscript, "--vanilla", str(script)], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr

    # Double-gzipped .RData.gz and .bz2 / .xz compressed .rds
    raw_rdata = (tmp_path / "dgelist.RData").read_bytes()
    (tmp_path / "double.RData.gz").write_bytes(gzip.compress(raw_rdata))
    raw_dgt = (tmp_path / "dgt.rds").read_bytes()
    (tmp_path / "dgt.rds.bz2").write_bytes(bz2.compress(raw_dgt))
    (tmp_path / "dgt.rds.xz").write_bytes(lzma.compress(raw_dgt))

    # the Rscript fallback reads .RData workspaces too
    orig_pure = cr._rds_via_rdata
    monkeypatch.setattr(cr, "_rds_via_rdata", lambda *_a, **_kw: None)
    xr, obsr, varr = cr.read_rds(tmp_path / "workspace.RData")
    assert xr.shape == (2, 3)
    assert list(obsr.index) == ["S1", "S2"]
    assert list(varr.index) == ["G1", "G2", "G3"]
    monkeypatch.setattr(cr, "_rds_via_rdata", orig_pure)

    # no Rscript: every read below is pure Python
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)

    xw, obsw, varw = cr.read_rds(tmp_path / "workspace.RData")
    assert xw.tolist() == [[10.0, 0.0, 3.0], [4.0, 5.0, 6.0]]
    assert list(obsw["condition"].astype(str)) == ["ctrl", "treat"]
    assert list(varw.index) == ["G1", "G2", "G3"]

    for fname in ("dgt.rds", "dgr.rds", "dgt.rds.bz2", "dgt.rds.xz"):
        xs, obss, vars_ = cr.read_rds(tmp_path / fname)
        assert xs.toarray().tolist() == [[10.0, 0.0, 3.0], [4.0, 5.0, 6.0]], fname
        assert list(obss.index) == ["S1", "S2"]
        assert list(vars_.index) == ["G1", "G2", "G3"]

    xn, _, _ = cr.read_rds(tmp_path / "ngc.rds")
    assert xn.toarray().tolist() == [[1.0, 0.0, 1.0], [1.0, 1.0, 1.0]]

    xd, _, _ = cr.read_rds(tmp_path / "dge.rds")
    assert xd.tolist() == [[10.0, 0.0, 3.0], [4.0, 5.0, 6.0]]

    for dge_file in ("dgelist.RData", "double.RData.gz"):
        xdl, obsdl, vardl = cr.read_rds(tmp_path / dge_file)
        assert xdl.tolist() == [[10.0, 0.0, 3.0], [4.0, 5.0, 6.0]]
        assert list(obsdl["condition"].astype(str)) == ["ctrl", "treat"]
        assert list(vardl["symbol"].astype(str)) == ["A", "B", "C"]

    xe, obse, _ = cr.read_rds(tmp_path / "elist.rds")
    assert xe.tolist() == [[10.0, 0.0, 3.0], [4.0, 5.0, 6.0]]
    assert list(obse["condition"].astype(str)) == ["ctrl", "treat"]

    xdf, obsdf, vardf = cr.read_rds(tmp_path / "df_counts.rds")
    assert xdf.tolist() == [[10.0, 0.0, 3.0], [4.0, 5.0, 6.0]]
    assert list(obsdf.index) == ["S1", "S2"]
    assert list(vardf.index) == ["G1", "G2", "G3"]
    assert list(vardf["symbol"].astype(str)) == ["A", "B", "C"]

    meta_df = read_sidecar(tmp_path / "cell_meta.RData")
    assert meta_df is not None
    assert list(meta_df["cell_type"].astype(str)) == ["T_cell", "B_cell"]


def test_loom_h5mu_rcc_and_single_tar_readers_roundtrip(tmp_path):
    """Loom, MuData (.h5mu), NanoString (.RCC), and single-file .tar.gz roundtrip."""
    import gzip
    import tarfile

    pytest.importorskip("anndata")
    h5py = pytest.importorskip("h5py")
    pytest.importorskip("scipy")

    # 1. .loom.gz (genes x cells in /matrix)
    loom_raw = tmp_path / "GSM1_raw.loom"
    with h5py.File(loom_raw, "w") as f:
        f.create_dataset("matrix", data=np.array([[1, 2], [0, 3], [4, 0]], dtype="i4"))
        ca = f.create_group("col_attrs")
        ca.create_dataset("CellID", data=np.array([b"AAAC-1", b"AAAG-1"]))
        ca.create_dataset("cell_type", data=np.array([b"T", b"B"]))
        ra = f.create_group("row_attrs")
        ra.create_dataset("Gene", data=np.array([b"CD3D", b"MS4A1", b"ACTB"]))
        ra.create_dataset("Accession", data=np.array([b"G1", b"G2", b"G3"]))
    loom_gz = tmp_path / "GSM1_sample.loom.gz"
    loom_gz.write_bytes(gzip.compress(loom_raw.read_bytes()))
    loom_raw.unlink()

    c_loom = SeqoutCounts("GSE1", cache_dir=tmp_path)
    c_loom._files = [SuppFile(f"{FTP}/GSM1_sample.loom.gz", Role.Loom, "GSM1")]
    ad_loom = c_loom.anndata()
    assert ad_loom.shape == (2, 3)
    assert list(ad_loom.obs_names) == ["AAAC-1", "AAAG-1"]
    assert list(ad_loom.obs["cell_type"]) == ["T", "B"]
    assert list(ad_loom.var_names) == ["CD3D", "MS4A1", "ACTB"]
    assert ad_loom.X.toarray().tolist() == [[1.0, 0.0, 4.0], [2.0, 3.0, 0.0]]

    # 2. .h5mu with global /obs and /mod/{rna, prot}
    import anndata as ad

    rna = ad.AnnData(
        X=np.array([[5.0, 1.0], [0.0, 7.0]], dtype=np.float32),
        obs=pd.DataFrame({"n_genes": [2, 1]}, index=["C1", "C2"]),
        var=pd.DataFrame({"symbol": ["A", "B"]}, index=["ENSG1", "ENSG2"]),
    )
    prot = ad.AnnData(
        X=np.array([[12.0], [3.0]], dtype=np.float32),
        obs=pd.DataFrame(index=["C1", "C2"]),
        var=pd.DataFrame(index=["CD45"]),
    )
    rna_p, prot_p, h5mu_p = (
        tmp_path / "r.h5ad",
        tmp_path / "p.h5ad",
        tmp_path / "GSM2_multi.h5mu",
    )
    rna.write_h5ad(rna_p)
    prot.write_h5ad(prot_p)
    with h5py.File(h5mu_p, "w") as f, h5py.File(rna_p) as fr, h5py.File(prot_p) as fp:
        mod = f.create_group("mod")
        fr.copy(fr["/"], mod, "rna")
        fp.copy(fp["/"], mod, "prot")
        # global /obs that carries donor annotation
        obs_g = f.create_group("obs")
        obs_g.attrs["encoding-type"] = "dataframe"
        obs_g.attrs["encoding-version"] = "0.2.0"
        obs_g.attrs["_index"] = "_index"
        obs_g.attrs["column-order"] = np.array(["donor"], dtype=object)
        dt = h5py.string_dtype(encoding="utf-8")
        obs_g.create_dataset("_index", data=np.array(["C1", "C2"], dtype=dt))
        obs_g.create_dataset("donor", data=np.array(["D1", "D2"], dtype=dt))

    c_mu = SeqoutCounts("GSE1", cache_dir=tmp_path)
    c_mu._files = [SuppFile(f"{FTP}/GSM2_multi.h5mu", Role.H5mu, "GSM2")]
    ad_rna = c_mu.anndata()
    assert ad_rna.shape == (2, 2)
    assert list(ad_rna.obs["donor"]) == ["D1", "D2"]

    mods = c_mu.modalities()
    assert set(mods) == {"rna", "adt"}
    assert mods["rna"].shape == (2, 2)
    assert mods["adt"].shape == (2, 1)
    assert list(mods["adt"].obs["donor"]) == ["D1", "D2"]
    # each modality is finished as any other unit is
    assert mods["adt"].uns["seqout"]["kind"] == "single_cell"
    assert mods["rna"].uns["seqout"]["format"] == "h5mu"

    # 3. NanoString .RCC.gz
    rcc_text = (
        "<Header>\nFileVersion,1.7\n</Header>\n"
        "<Sample_Attributes>\nID,SampleA\n</Sample_Attributes>\n"
        "<Lane_Attributes>\nID,1\nFovCount,280\nBindingDensity,0.45\n</Lane_Attributes>\n"
        "<Code_Summary>\n"
        "CodeClass,Name,Accession,Count\n"
        "Endogenous,STAT1,NM_007315.3,412\n"
        "Positive,POS_A,ERCC_001,1024\n"
        "</Code_Summary>\n"
    )
    (tmp_path / "GSM3_lane1.RCC.gz").write_bytes(gzip.compress(rcc_text.encode()))
    c_rcc = SeqoutCounts("GSE1", cache_dir=tmp_path)
    c_rcc._files = [SuppFile(f"{FTP}/GSM3_lane1.RCC.gz", Role.Rcc, "GSM3")]
    m_rcc = c_rcc.matrix()
    assert m_rcc.kind == "bulk"
    assert m_rcc.fmt == "rcc"
    assert list(m_rcc.obs.index) == ["GSM3"]
    assert m_rcc.obs.loc["GSM3", "lane_FovCount"] == 280.0
    assert list(m_rcc.var.index) == ["STAT1", "POS_A"]
    assert m_rcc.X.tolist() == [[412.0, 1024.0]]

    # 4. Single-file .tar.gz wrapper around matrix.mtx
    mtx_file = tmp_path / "raw_matrix.mtx"
    mtx_file.write_text(
        "%%MatrixMarket matrix coordinate integer general\n2 2 2\n1 1 9\n2 2 4\n"
    )
    with tarfile.open(tmp_path / "GSM4_matrix.mtx.tar.gz", "w:gz") as tf:
        tf.add(mtx_file, arcname="matrix.mtx")
    (tmp_path / "GSM4_barcodes.tsv.gz").write_bytes(gzip.compress(b"BC1\nBC2\n"))
    (tmp_path / "GSM4_features.tsv.gz").write_bytes(
        gzip.compress(b"G1\tGene1\nG2\tGene2\n")
    )
    c_tar = SeqoutCounts("GSE1", cache_dir=tmp_path)
    c_tar._files = [
        SuppFile(
            f"{FTP}/{n}",
            classify(n),
            "GSM4",
        )
        for n in (
            "GSM4_matrix.mtx.tar.gz",
            "GSM4_barcodes.tsv.gz",
            "GSM4_features.tsv.gz",
        )
    ]
    assert c_tar.matrix().X.toarray().tolist() == [[9.0, 0.0], [0.0, 4.0]]


def test_tbi_gz_fragments_and_spatial_coordinates_reach_anndata(tmp_path):
    """Fragments (.tbi.gz -> .tbi) and SpaceRanger spatial coords reach AnnData."""
    import gzip

    pytest.importorskip("anndata")
    pytest.importorskip("scipy")

    (tmp_path / "GSM1_matrix.mtx.gz").write_bytes(
        gzip.compress(
            b"%%MatrixMarket matrix coordinate integer general\n2 2 2\n1 1 5\n2 2 8\n"
        )
    )
    (tmp_path / "GSM1_barcodes.tsv.gz").write_bytes(
        gzip.compress(b"AAACCTGAGAAACCAT-1\nAAACCTGAGAAACCGC-1\n")
    )
    (tmp_path / "GSM1_features.tsv.gz").write_bytes(
        gzip.compress(b"G1\tSOX2\tGene Expression\nchr1:100-200\tchr1:100-200\tPeaks\n")
    )
    (tmp_path / "GSM1_atac_fragments.tsv.gz").write_bytes(
        gzip.compress(b"chr1\t100\t200\tAAACCTGAGAAACCAT-1\t1\n")
    )
    (tmp_path / "GSM1_atac_fragments.tsv.gz.tbi.gz").write_bytes(
        gzip.compress(b"TBI\x01mock_index")
    )
    (tmp_path / "GSM1_tissue_positions.csv.gz").write_bytes(
        gzip.compress(
            b"barcode,in_tissue,array_row,array_col,pxl_row_in_fullres,pxl_col_in_fullres\n"
            b"AAACCTGAGAAACCAT-1,1,10,20,1050,2080\n"
            b"AAACCTGAGAAACCGC-1,1,11,21,1150,2180\n"
        )
    )

    c = SeqoutCounts("GSE1", cache_dir=tmp_path, feature_type=None)
    c._files = [
        SuppFile(f"{FTP}/{n}", classify(n), "GSM1")
        for n in (
            "GSM1_matrix.mtx.gz",
            "GSM1_barcodes.tsv.gz",
            "GSM1_features.tsv.gz",
            "GSM1_atac_fragments.tsv.gz",
            "GSM1_atac_fragments.tsv.gz.tbi.gz",
            "GSM1_tissue_positions.csv.gz",
        )
    ]

    frags_meta = c.fragments(download=False)
    assert list(frags_meta["indexed"]) == [True]

    adata_lazy = c.anndata(fragments=False)
    assert "spatial" in adata_lazy.obsm
    assert adata_lazy.obsm["spatial"].tolist() == [[2080.0, 1050.0], [2180.0, 1150.0]]
    assert len(adata_lazy.uns["seqout"]["fragments"]) == 1

    adata_dl = c.anndata(fragments=True)
    assert "GSM1" in adata_dl.uns["files"]["fragments"]
    assert (tmp_path / "GSM1_atac_fragments.tsv.gz.tbi").read_bytes() == (
        b"TBI\x01mock_index"
    )

    mods = c.modalities(fragments=True)
    assert set(mods) == {"rna", "atac"}
    assert "GSM1" in mods["atac"].uns["files"]["fragments"]


def test_sparsity_and_bounded_memory_across_h5_tables_rds_and_annotation(
    tmp_path, monkeypatch
):
    """Sparse-in-disguise HDF5, tables, R matrices, and quick_annotation stay sparse."""
    pytest.importorskip("anndata")
    h5py = pytest.importorskip("h5py")
    sparse = pytest.importorskip("scipy.sparse")
    import anndata as ad

    from seqout import counts_readers as crd
    from seqout import quick_annotation
    from seqout.counts_rds import _dense_to_obs_by_var

    # 1. Dense /X in .h5ad (>= 250k elements, mostly zeros) streams into CSR
    dense_sc = np.zeros((600, 500), dtype=np.float32)
    dense_sc[0, 0] = 12.0
    dense_sc[599, 499] = 7.0
    h5ad_p = tmp_path / "dense_sc.h5ad"
    ad.AnnData(
        X=dense_sc,
        obs=pd.DataFrame(index=[f"c{i}" for i in range(600)]),
        var=pd.DataFrame(index=[f"g{j}" for j in range(500)]),
    ).write_h5ad(h5ad_p)
    loaded = crd.read_h5ad(h5ad_p)
    assert sparse.issparse(loaded.X)
    assert loaded.X.format == "csr"
    assert float(loaded.X.sum()) == 19.0

    # 2. Single-assay read_h5mu reads only the chosen modality
    mu_p = tmp_path / "selective.h5mu"
    with h5py.File(mu_p, "w") as f, h5py.File(h5ad_p, "r") as src:
        mod = f.create_group("mod")
        src.copy(src["/"], mod, "rna")
        # broken: a read of /mod/atac raises
        atac = mod.create_group("atac")
        atac.create_dataset("X", data=np.array([1, 2, 3]))
    x_mu, obs_mu, var_mu = crd.read_h5mu(mu_p, assay="rna")
    assert sparse.issparse(x_mu)
    assert len(obs_mu) == 600
    assert len(var_mu) == 500

    # 3. Single-cell delimited count table streams into CSR
    barcodes = [f"AAACCTGAGAAACCA-{i + 1}" for i in range(80)]
    tbl_p = tmp_path / "sc_table.tsv"
    rows = ["gene\t" + "\t".join(barcodes)]
    for g in range(20):
        vals = ["0"] * 80
        if g == 0:
            vals[0] = "5"
        rows.append(f"G{g}\t" + "\t".join(vals))
    tbl_p.write_text("\n".join(rows) + "\n")
    x_tbl, obs_tbl, _ = crd.read_table(tbl_p)
    assert sparse.issparse(x_tbl)
    assert x_tbl.shape == (80, 20)
    assert list(obs_tbl.index[:2]) == barcodes[:2]
    assert float(x_tbl.sum()) == 5.0

    # 4. Dense R matrix (>= 250k elements, mostly zeros) converts to CSR in slabs
    x_rds = _dense_to_obs_by_var(dense_sc.T, transpose=True)
    assert sparse.issparse(x_rds)
    assert x_rds.shape == (600, 500)
    assert float(x_rds.sum()) == 19.0

    # 5. quick_annotation on a sparse matrix never calls .todense() or .toarray()
    sp_mat = sparse.csr_matrix(
        [[10.0, 0.0], [8.0, 0.0], [0.0, 11.0], [0.0, 9.0]], dtype=np.float32
    )
    monkeypatch.setattr(
        type(sp_mat),
        "todense",
        lambda *_a, **_kw: pytest.fail("quick_annotation densified sparse matrix!"),
    )
    cm = CountMatrix(
        X=sp_mat,
        obs=pd.DataFrame(index=["c0", "c1", "c2", "c3"]),
        var=pd.DataFrame(index=["CD3D", "MS4A1"]),
        kind="single_cell",
        fmt="10x_mtx",
    )
    labels = quick_annotation(cm, ["0", "0", "1", "1"], {"T": ["CD3D"], "B": ["MS4A1"]})
    assert labels["0"] == "T"
    assert labels["1"] == "B"


def _make_tiny_png(width: int = 4, height: int = 3) -> bytes:
    import struct
    import zlib

    def chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype + payload) & 0xFFFFFFFF
        return (
            struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    raw = b"".join(b"\x00" + bytes(range(width * 3)) for _ in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def test_spatial_visium_uns_and_none_url_filtering(tmp_path):
    import gzip
    import json

    pytest.importorskip("anndata")
    sparse = pytest.importorskip("scipy.sparse")

    cache = tmp_path / "cache"
    cache.mkdir()
    # hires left absent: it must be skipped
    (cache / "GSM1_matrix.mtx").write_text(
        "%%MatrixMarket matrix coordinate integer general\n2 2 2\n1 1 5\n2 2 9\n",
        encoding="utf-8",
    )
    (cache / "GSM1_barcodes.tsv").write_text(
        "AAACCGGGTAGGTACC-1\nAAACCGTTCGTCCAGG-1\n", encoding="utf-8"
    )
    (cache / "GSM1_features.tsv").write_text(
        "ENSG1\tCD3D\tGene Expression\nENSG2\tMS4A1\tGene Expression\n",
        encoding="utf-8",
    )
    with gzip.open(
        cache / "GSM1_tissue_positions_list.csv.gz", "wt", encoding="utf-8"
    ) as f:
        f.write(
            "AAACCGGGTAGGTACC-1,1,10,20,100,200\nAAACCGTTCGTCCAGG-1,1,11,21,150,250\n"
        )
    with gzip.open(
        cache / "GSM1_scalefactors_json.json.gz", "wt", encoding="utf-8"
    ) as f:
        json.dump({"tissue_lowres_scalef": 0.05, "spot_diameter_fullres": 90.0}, f)
    with gzip.open(cache / "GSM1_tissue_lowres_image.png.gz", "wb") as f:
        f.write(_make_tiny_png(4, 3))

    fetched_urls: list[str] = []

    class _FakeSpatialClient:
        def fetch_geo_sample_detailed_metadata(self, _acc):
            return SimpleNamespace(
                sample=SimpleNamespace(
                    accession="GSM1",
                    platform_ref="GPL24676",
                    title="slice1",
                    characteristics=[],
                    supplementary_data=[
                        "NONE",
                        "https://h/GSM1_matrix.mtx",
                        "https://h/GSM1_barcodes.tsv",
                        "https://h/GSM1_features.tsv",
                        "https://h/GSM1_tissue_positions_list.csv.gz",
                        "https://h/GSM1_scalefactors_json.json.gz",
                        "https://h/GSM1_tissue_lowres_image.png.gz",
                        "https://h/GSM1_tissue_hires_image.png.gz",
                    ],
                )
            )

        def download_files(self, urls, *_a, **_kw):
            fetched_urls.extend(urls)

    c = SeqoutCounts(
        "GSM1", client=_FakeSpatialClient(), cache_dir=cache, progress=False
    )
    assert all(f.url != "NONE" for f in c.files())
    ad = c.anndata()
    assert list(ad.var_names) == ["CD3D", "MS4A1"]
    assert fetched_urls == [], "hires PNG must be skipped when lowres PNG is present"
    assert ad.obsm["spatial"].shape == (2, 2)
    assert list(ad.obsm["spatial"][0]) == [200.0, 100.0]
    assert "GSM1" in ad.uns["spatial"]
    sp_uns = ad.uns["spatial"]["GSM1"]
    assert sp_uns["scalefactors"]["tissue_lowres_scalef"] == 0.05
    assert sp_uns["images"]["lowres"].shape == (3, 4, 3)

    # Multi-slice bind_counts preserves every slice's uns['spatial']
    cm1 = c.matrix()
    cm2 = CountMatrix(
        X=sparse.csr_matrix([[1, 0], [0, 2]]),
        obs=cm1.obs.copy(),
        var=cm1.var.copy(),
        kind="single_cell",
        fmt="10x_mtx",
        accession="GSM2",
        spatial_dir=cache / "GSM1.spatial",
    )
    merged = bind_counts({"GSM1": cm1, "GSM2": cm2})
    assert set(merged.uns["spatial"].keys()) == {"GSM1", "GSM2"}
    assert merged.obsm["spatial"].shape == (4, 2)


def test_h5ad_prefers_integer_counts_layer_and_misnamed_loom_falls_back(tmp_path):
    ad = pytest.importorskip("anndata")
    sparse = pytest.importorskip("scipy.sparse")
    from seqout.counts_readers import read_h5ad, read_loom

    x_float = sparse.csr_matrix([[1.23, 0.0], [0.0, 2.45]])
    x_raw = sparse.csr_matrix([[5.0, 0.0], [0.0, 11.0]])
    a = ad.AnnData(
        X=x_float,
        obs=pd.DataFrame({"ct": ["T", "B"]}, index=["c1", "c2"]),
        var=pd.DataFrame(index=["G1", "G2"]),
        layers={"counts": x_raw},
    )
    h5ad_p = tmp_path / "norm.h5ad"
    a.write_h5ad(h5ad_p)
    loaded = read_h5ad(h5ad_p)
    assert loaded.X.toarray().tolist() == [[5.0, 0.0], [0.0, 11.0]]

    loom_p = tmp_path / "misnamed.loom"
    a.write_h5ad(loom_p)
    m, obs, var = read_loom(loom_p)
    assert m.toarray().tolist() == [[5.0, 0.0], [0.0, 11.0]]
    assert list(obs["ct"]) == ["T", "B"]
    assert list(var.index) == ["G1", "G2"]


@pytest.mark.network
def test_real_mcp_discovered_datasets_across_formats(tmp_path, monkeypatch):
    """Live end-to-end checks on real GEO datasets discovered via seqout.org/mcp."""
    import shutil

    pytest.importorskip("anndata")
    pytest.importorskip("h5py")
    pytest.importorskip("rdata")
    pytest.importorskip("scipy")

    # 1. Manifest & .tbi.gz discovery across loom, h5mu, and ATAC fragments
    with SeqoutCounts("GSE153596", assay=None) as c_loom_series:
        man = c_loom_series.manifest()
        assert "loom" in set(man["format"])
        assert man["sample"].dropna().nunique() >= 12

    with SeqoutCounts("GSE305370", assay=None) as c_h5mu_series:
        man = c_h5mu_series.manifest()
        assert "h5mu" in set(man["format"])

    with SeqoutCounts("GSE279314", assay=None) as c_tbi:
        frags = c_tbi.fragments()
        assert len(frags) == 1
        assert bool(frags["indexed"].iloc[0]) is True

    # 2. Pure-Python reading of real deposited .RData.gz and .rda.gz (no Rscript)
    orig_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    try:
        # GSE223674: real edgeR DGEList in .RData.gz
        with SeqoutCounts(
            "GSE223674", cache_dir=tmp_path / "gse223674", progress=False
        ) as c_dge:
            ad_dge = c_dge.anndata()
            assert ad_dge.n_obs >= 4
            assert ad_dge.n_vars > 10000
            assert ad_dge.obs.shape[1] >= 1

        # GSE126165: real expression matrix in .rda.gz
        with SeqoutCounts(
            "GSE126165", cache_dir=tmp_path / "gse126165", progress=False
        ) as c_rda:
            ad_rda = c_rda.anndata()
            assert ad_rda.n_obs >= 2
            assert ad_rda.n_vars > 1000

        # GSE206437: real RangedSummarizedExperiment in .rda.gz
        with SeqoutCounts(
            "GSE206437", cache_dir=tmp_path / "gse206437", progress=False
        ) as c_rse:
            ad_rse = c_rse.anndata()
            assert ad_rse.n_obs >= 4
            assert ad_rse.n_vars > 10000
            assert ad_rse.obs.shape[1] >= 1
    finally:
        monkeypatch.setattr(shutil, "which", orig_which)

    # 3. GSE292261: real Smart-seq2 .loom.gz
    with SeqoutCounts(
        "GSE292261", cache_dir=tmp_path / "gse292261", progress=False
    ) as c_loom:
        ad_loom = c_loom.anndata()
        assert ad_loom.n_obs > 50
        assert ad_loom.n_vars > 5000

    # 4. GSE329267 (GSM9700414): real NanoString .RCC.gz
    with SeqoutCounts(
        gsm="GSM9700414", cache_dir=tmp_path / "gsm9700414", progress=False
    ) as c_rcc:
        ad_rcc = c_rcc.anndata()
        assert ad_rcc.n_obs == 1
        assert ad_rcc.n_vars > 100
        assert "code_class" in ad_rcc.var.columns

    # 5. GSE117956 (GSM3315842): real 10x_mtx + .ident.tsv.gz cell-identity sidecar
    with SeqoutCounts(
        gsm="GSM3315842", cache_dir=tmp_path / "gsm3315842", progress=False
    ) as c_mtx:
        ad_mtx = c_mtx.anndata()
        assert ad_mtx.n_obs == 4408
        assert ad_mtx.n_vars == 38
        assert ad_mtx.obs.shape[1] >= 1

    # 6. GSE293427 (GSM8881930): real 10x Visium with lowres PNG
    sp_cache = tmp_path / "gsm8881930"
    with SeqoutCounts(gsm="GSM8881930", cache_dir=sp_cache, progress=False) as c_vis:
        ad_vis = c_vis.anndata()
        assert ad_vis.n_obs == 601
        assert ad_vis.obsm["spatial"].shape == (601, 2)
        assert "GSM8881930" in ad_vis.uns["spatial"]
        assert "lowres" in ad_vis.uns["spatial"]["GSM8881930"]["images"]
        assert (
            "tissue_lowres_scalef"
            in ad_vis.uns["spatial"]["GSM8881930"]["scalefactors"]
        )
        assert not any("hires" in p.name for p in sp_cache.glob("*.png*"))


def test_spatial_technologies_offline_roundtrip(tmp_path, monkeypatch):
    """Offline checks across spatial platforms, h5ad, and rds."""
    import shutil

    import duckdb

    ad = pytest.importorskip("anndata")
    sparse = pytest.importorskip("scipy.sparse")

    def write_parquet(df: pd.DataFrame, dst: Path) -> Path:
        with duckdb.connect(":memory:") as con:
            con.register("t", df)
            q = str(dst).replace("'", "''")
            con.execute(f"COPY t TO '{q}' (FORMAT PARQUET)")
        return dst

    def local_client(sample_id: str, names: list[str]):
        class _Client:
            def fetch_geo_sample_detailed_metadata(self, _acc):
                return SimpleNamespace(
                    sample=SimpleNamespace(
                        accession=sample_id,
                        platform_ref="GPL24676",
                        supplementary_data=[f"https://h/{n}" for n in names],
                    )
                )

            def download_files(self, *_a, **_kw):
                return []

        return _Client()

    # 1. Visium HD: multi-bin ranking (016um > 008um > 002um) + parquet positions
    hd_dir = tmp_path / "visium_hd"
    hd_dir.mkdir()
    bcs = ["s_016um_00001_00001-1", "s_016um_00001_00002-1"]
    for res in ("002um", "008um", "016um"):
        (hd_dir / f"GSM1_square_{res}_matrix.mtx").write_text(
            "%%MatrixMarket matrix coordinate integer general\n2 2 2\n1 1 5\n2 2 7\n"
        )
        (hd_dir / f"GSM1_square_{res}_barcodes.tsv").write_text("\n".join(bcs) + "\n")
        (hd_dir / f"GSM1_square_{res}_features.tsv").write_text(
            "G1\tG1\tGene Expression\nG2\tG2\tGene Expression\n"
        )
    (hd_dir / "GSM1_molecule_info.h5").write_bytes(b"unused")
    (hd_dir / "GSM1_feature_slice.h5").write_bytes(b"unused")
    write_parquet(
        pd.DataFrame(
            {
                "barcode": bcs,
                "in_tissue": [1, 1],
                "array_row": [1, 1],
                "array_col": [1, 2],
                "pxl_row_in_fullres": [10.0, 20.0],
                "pxl_col_in_fullres": [30.0, 40.0],
            }
        ),
        hd_dir / "GSM1_square_016um_tissue_positions.parquet",
    )
    write_parquet(
        pd.DataFrame(
            {
                "barcode": ["s_002um_00001_00001-1"],
                "in_tissue": [1],
                "array_row": [1],
                "array_col": [1],
                "pxl_row_in_fullres": [999.0],
                "pxl_col_in_fullres": [999.0],
            }
        ),
        hd_dir / "GSM1_square_002um_tissue_positions.parquet",
    )
    (hd_dir / "GSM1_square_016um_scalefactors_json.json").write_text(
        '{"spot_diameter_fullres": 16.0, "tissue_lowres_scalef": 0.05}'
    )
    c_hd = SeqoutCounts(
        "GSM1",
        client=local_client("GSM1", sorted(p.name for p in hd_dir.iterdir())),
        cache_dir=hd_dir,
        sample_metadata=False,
        progress=False,
    )
    man_hd = c_hd.manifest()
    assert len(man_hd) == 3
    pref_hd = man_hd[man_hd["preferred"]]
    assert len(pref_hd) == 1
    assert "016um" in pref_hd["unit"].iloc[0]
    ad_hd = c_hd.anndata()
    assert ad_hd.obsm["spatial"].tolist() == [[30.0, 10.0], [40.0, 20.0]]
    assert (hd_dir / "GSM1_016um.spatial" / "tissue_positions.csv").is_file()

    # 2. 10x Xenium: 10x_mtx + cells.parquet (transcripts.parquet skipped)
    xen_dir = tmp_path / "xenium"
    xen_dir.mkdir()
    (xen_dir / "GSM10_matrix.mtx").write_text(
        "%%MatrixMarket matrix coordinate integer general\n2 3 3\n1 1 4\n2 2 6\n1 3 2\n"
    )
    (xen_dir / "GSM10_barcodes.tsv").write_text("aaa-1\nbbb-1\nccc-1\n")
    (xen_dir / "GSM10_features.tsv").write_text(
        "EPCAM\tEPCAM\tGene Expression\nPTPRC\tPTPRC\tGene Expression\n"
    )
    write_parquet(
        pd.DataFrame(
            {
                "cell_id": ["aaa-1", "bbb-1", "ccc-1"],
                "x_centroid": [100.5, 110.5, 120.5],
                "y_centroid": [200.25, 210.25, 220.25],
                "cell_area": [45.0, 50.0, 55.0],
            }
        ),
        xen_dir / "GSM10_cells.parquet",
    )
    write_parquet(pd.DataFrame({"x": [1, 2]}), xen_dir / "GSM10_transcripts.parquet")
    c_xen = SeqoutCounts(
        "GSM10",
        client=local_client("GSM10", sorted(p.name for p in xen_dir.iterdir())),
        cache_dir=xen_dir,
        sample_metadata=False,
        progress=False,
    )
    ad_xen = c_xen.anndata()
    assert ad_xen.obsm["spatial"].tolist() == [
        [100.5, 200.25],
        [110.5, 210.25],
        [120.5, 220.25],
    ]
    assert "GSM10" in ad_xen.uns["spatial"]

    # 3. NanoString CosMx SMI: fov,cell_ID exprMat + c_<slide>_<fov>_<cell_ID> metadata
    cos_dir = tmp_path / "cosmx"
    cos_dir.mkdir()
    (cos_dir / "GSM20_exprMat_file.csv").write_text(
        "fov,cell_ID,A1BG,GC,EPCAM\n12,1,3,5,0\n12,2,0,2,8\n13,1,1,0,4\n"
    )
    (cos_dir / "GSM20_metadata_file.csv").write_text(
        "cell,fov,CenterX_global_px,CenterY_global_px,cell_type\n"
        "c_1_12_1,12,1050,2050,Epithelial\n"
        "c_1_12_2,12,1080,2090,T_cell\n"
        "c_1_13_1,13,3100,4100,Macrophage\n"
    )
    (cos_dir / "GSM20_tx_file.csv").write_text("fov,x,y\n12,1,2\n")
    c_cos = SeqoutCounts(
        "GSM20",
        client=local_client("GSM20", sorted(p.name for p in cos_dir.iterdir())),
        cache_dir=cos_dir,
        sample_metadata=False,
        progress=False,
    )
    ad_cos = c_cos.anndata()
    assert list(ad_cos.var_names) == ["A1BG", "GC", "EPCAM"]
    assert list(ad_cos.obs["cell_type"]) == ["Epithelial", "T_cell", "Macrophage"]
    assert ad_cos.obsm["spatial"].tolist() == [
        [1050.0, 2050.0],
        [1080.0, 2090.0],
        [3100.0, 4100.0],
    ]

    # 4. Vizgen MERSCOPE / MERFISH: 39-digit EntityIDs in cell_by_gene + cell_metadata
    mer_dir = tmp_path / "merscope"
    mer_dir.mkdir()
    id1 = "137468982867846932712813558794131345991"
    id2 = "137468982867846932712813558794131345992"
    (mer_dir / "GSM30_cell_by_gene.csv").write_text(
        f",Acta2,Ccl21a,Ifit3\n{id1},4,0,1\n{id2},0,7,2\n"
    )
    (mer_dir / "GSM30_cell_metadata.csv").write_text(
        f",fov,volume,center_x,center_y\n{id1},0,310.5,512.25,612.75\n{id2},0,295.0,530.5,640.0\n"
    )
    (mer_dir / "GSM30_micron_to_mosaic_pixel_transform.csv").write_text(
        "1,0,0\n0,1,0\n0,0,1\n"
    )
    c_mer = SeqoutCounts(
        "GSM30",
        client=local_client("GSM30", sorted(p.name for p in mer_dir.iterdir())),
        cache_dir=mer_dir,
        sample_metadata=False,
        progress=False,
    )
    ad_mer = c_mer.anndata()
    assert list(ad_mer.obs_names) == [id1, id2]
    assert ad_mer.obsm["spatial"].tolist() == [[512.25, 612.75], [530.5, 640.0]]

    # 5. Curio Seeker / Slide-seq: headerless bead_coordinates.txt + rawimage demotion
    cur_dir = tmp_path / "curio"
    cur_dir.mkdir()
    bc1, bc2 = "CTTTGCCCCTTAGN", "AAACCTGAGAAACC"
    (cur_dir / "GSM40_digital_expression.txt").write_text(
        f"GENE\t{bc1}\t{bc2}\nG1\t5\t0\nG2\t1\t9\n"
    )
    (cur_dir / "GSM40_bead_coordinates.txt").write_text(
        f"{bc1}\t5427.1\t2005.8\n{bc2}\t5500.4\t2100.2\n"
    )
    (cur_dir / "GSM40_puck_rawimage.tar.gz").write_bytes(b"unused")
    c_cur = SeqoutCounts(
        "GSM40",
        client=local_client("GSM40", sorted(p.name for p in cur_dir.iterdir())),
        cache_dir=cur_dir,
        sample_metadata=False,
        progress=False,
    )
    assert c_cur.manifest().query("preferred")["format"].iloc[0] == "table"
    ad_cur = c_cur.anndata()
    assert ad_cur.obsm["spatial"].tolist() == [[5427.1, 2005.8], [5500.4, 2100.2]]

    # 6. DBiT-seq: "<x>x<y>" spot grid IDs in column 0
    dbit_dir = tmp_path / "dbit"
    dbit_dir.mkdir()
    spots = [f"{i}x{i + 5}" for i in range(1, 41)]
    (dbit_dir / "GSM50_FFPE-1.tsv").write_text(
        "X\tPpp1r14c\tGc\tMthfd1l\n" + "\n".join(f"{s}\t2\t0\t0" for s in spots) + "\n"
    )
    c_dbit = SeqoutCounts(
        "GSM50",
        client=local_client("GSM50", ["GSM50_FFPE-1.tsv"]),
        cache_dir=dbit_dir,
        sample_metadata=False,
        progress=False,
    )
    ad_dbit = c_dbit.anndata()
    assert ad_dbit.shape == (40, 3)
    assert ad_dbit.obsm["spatial"][:2].tolist() == [[1.0, 6.0], [2.0, 7.0]]

    # 7. NanoString GeoMx DSP: .dcc reader + .dcc-suffixed ROI metadata join
    from seqout.counts_readers import read_dcc

    dcc_p = tmp_path / "GSM9442470_DSP-1001-A01.dcc"
    dcc_p.write_text(
        "<Header>\nFileVersion,0.02\n</Header>\n"
        "<Scan_Attributes>\nID,DSP-1001-A01\nPlate_ID,1001\nWell,A01\n</Scan_Attributes>\n"
        "<NGS_Processing_Attributes>\nRaw,10000\nAligned,9500\numiQ30,0.99\n</NGS_Processing_Attributes>\n"
        "<Code_Summary>\nRTS001,25\nRTS002,42\n</Code_Summary>\n"
    )
    x_dcc, obs_dcc, var_dcc = read_dcc(dcc_p)
    assert x_dcc.shape == (1, 2)
    assert list(obs_dcc.index) == ["DSP-1001-A01"]
    assert obs_dcc["ngs_Aligned"].iloc[0] == 9500.0
    assert list(var_dcc.index) == ["RTS001", "RTS002"]

    geo_dir = tmp_path / "geomx"
    geo_dir.mkdir()
    (geo_dir / "GSM60_matrix.mtx").write_text(
        "%%MatrixMarket matrix coordinate integer general\n2 2 2\n1 1 12\n2 2 19\n"
    )
    (geo_dir / "GSM60_barcodes.tsv").write_text("DSP-1001-A01\nDSP-1001-A02\n")
    (geo_dir / "GSM60_features.tsv").write_text("CD8A\tCD8A\nCD4\tCD4\n")
    (geo_dir / "GSM60_metadata.csv").write_text(
        "Sample_ID,ROI.Coordinate.X,ROI.Coordinate.Y\n"
        "DSP-1001-A01.dcc,4500,8200\n"
        "DSP-1001-A02.dcc,4900,8600\n"
    )
    c_geo = SeqoutCounts(
        "GSM60",
        client=local_client("GSM60", sorted(p.name for p in geo_dir.iterdir())),
        cache_dir=geo_dir,
        sample_metadata=False,
        progress=False,
    )
    ad_geo = c_geo.anndata()
    assert ad_geo.obsm["spatial"].tolist() == [[4500.0, 8200.0], [4900.0, 8600.0]]

    # 8. Spatial .h5ad preserves /obsm/spatial and /uns/spatial
    h5_dir = tmp_path / "h5ad_sp"
    h5_dir.mkdir()
    src_ad = ad.AnnData(
        X=sparse.csr_matrix([[3.0, 0.0], [0.0, 5.0]]),
        obs=pd.DataFrame({"ct": ["A", "B"]}, index=["c1", "c2"]),
        var=pd.DataFrame(index=["G1", "G2"]),
        obsm={"spatial": np.array([[12.5, 34.5], [56.5, 78.5]])},
        uns={"spatial": {"sliceA": {"metadata": {"source": "custom"}}}},
    )
    src_ad.write_h5ad(h5_dir / "GSM70_sp.h5ad")
    c_h5 = SeqoutCounts(
        "GSM70",
        client=local_client("GSM70", ["GSM70_sp.h5ad"]),
        cache_dir=h5_dir,
        sample_metadata=False,
        progress=False,
    )
    ad_h5 = c_h5.anndata()
    assert ad_h5.obsm["spatial"].tolist() == [[12.5, 34.5], [56.5, 78.5]]
    assert "sliceA" in ad_h5.uns["spatial"]

    # 9. Pure-Python reading of SpatialExperiment .rds (with Rscript disabled)
    rscript = shutil.which("Rscript")
    if rscript is not None:
        import subprocess

        spe_rds = tmp_path / "GSM80_spe.rds"
        r_code = (
            'if (!requireNamespace("SpatialExperiment", quietly = TRUE)) '
            "quit(status = 2); "
            "m <- Matrix::Matrix(c(1, 0, 0, 2), 2, 2, sparse = TRUE, "
            'dimnames = list(c("G1", "G2"), c("c1", "c2"))); '
            "sc <- matrix(c(11, 22, 33, 44), nrow = 2, "
            'dimnames = list(c("c1", "c2"), c("x", "y"))); '
            "spe <- SpatialExperiment::SpatialExperiment("
            "assays = list(counts = m), spatialCoords = sc); "
            f"saveRDS(spe, {str(spe_rds)!r})"
        )
        rc = subprocess.run(  # noqa: S603
            [rscript, "--vanilla", "-e", r_code],
            check=False,
            capture_output=True,
        )
        if rc.returncode == 0 and spe_rds.exists():
            monkeypatch.setattr(shutil, "which", lambda _cmd: None)
            rds_dir = tmp_path / "rds_sp"
            rds_dir.mkdir()
            shutil.copyfile(spe_rds, rds_dir / "GSM80_spe.rds")
            c_rds = SeqoutCounts(
                "GSM80",
                client=local_client("GSM80", ["GSM80_spe.rds"]),
                cache_dir=rds_dir,
                sample_metadata=False,
                progress=False,
            )
            ad_rds = c_rds.anndata()
            assert ad_rds.obsm["spatial"].tolist() == [[11.0, 33.0], [22.0, 44.0]]


@pytest.mark.network
def test_real_mcp_spatial_technologies(tmp_path):
    """Live checks on real GEO spatial datasets across platforms from Seqout MCP."""
    pytest.importorskip("anndata")
    pytest.importorskip("scipy")
    import scipy.sparse as sp

    # 1. Visium HD & Stereo-seq manifest checks (parquet metadata + multi-bin ranking)
    with SeqoutCounts("GSM8594567", progress=False) as c_vhd1:
        m1 = c_vhd1.manifest()
        assert bool(m1.loc[m1["preferred"], "has_metadata"].iloc[0]) is True

    with SeqoutCounts("GSM9324328", progress=False) as c_vhd2:
        m2 = c_vhd2.manifest()
        pref_unit = m2.loc[m2["preferred"], "unit"].iloc[0]
        assert "016um" in pref_unit
        assert not m2["unit"].str.contains("molecule_info|feature_slice").any()

    with SeqoutCounts("GSM9038419", progress=False) as c_stereo:
        ms = c_stereo.manifest()
        assert bool(ms.loc[ms["preferred"], "has_metadata"].iloc[0]) is True

    # 2. Live AnnData + obsm['spatial'] across spatial platforms
    cases = [
        ("GSM9937015", None, 4000, 10000),  # 10x Visium v2 CytAssist
        ("GSM10064440", None, 10000, 300),  # 10x Xenium (cells.parquet.gz)
        ("GSE346380", None, 10000, 6000),  # NanoString CosMx SMI
        ("GSM9613077", None, 50000, 300),  # Vizgen MERSCOPE / MERFISH (128-bit IDs)
        ("GSE289299", "GSM8788640", 10000, 10000),  # Curio Seeker (headerless coords)
        ("GSM6957676", None, 10000, 10000),  # Slide-seq (slideseq_coords.csv.gz)
        ("GSM4745615", None, 1000, 10000),  # DBiT-seq (<x>x<y> spot grid)
        ("GSE278436", None, 50, 10000),  # NanoString GeoMx DSP (ROI coords)
    ]
    for acc, samp, min_obs, min_vars in cases:
        with SeqoutCounts(acc, cache_dir=tmp_path / acc, progress=False) as c:
            adata = c.anndata(sample=samp)
            assert adata.n_obs >= min_obs, acc
            assert adata.n_vars >= min_vars, acc
            assert sp.issparse(adata.X), f"{acc} should stay sparse"
            assert "spatial" in adata.obsm, acc
            assert adata.obsm["spatial"].shape == (adata.n_obs, 2), acc
            assert "spatial" in adata.uns, acc

    # 3. Real GeoMx DSP .dcc.gz single-ROI file (GSM9442470)
    with SeqoutCounts(
        "GSM9442470", cache_dir=tmp_path / "GSM9442470", progress=False
    ) as c_dcc:
        ad_dcc = c_dcc.anndata()
        assert ad_dcc.n_obs == 1
        assert ad_dcc.n_vars > 10000


def test_an_experiment_takes_its_files_from_the_supplementary_endpoint(tmp_path):
    """ArrayExpress and GEA attach files to the experiment, and GEA zips them."""
    base = (
        "https://ddbj.nig.ac.jp/public/ddbj_database/gea/experiment/E-GEAD-000/E-GEAD-1"
    )
    names = (
        "E-GEAD-1.idf.txt",
        "E-GEAD-1.sdrf.txt",
        "raw_data_files.tar.gz",
        "pbmc.h5ad",
    )

    class Fake:
        def fetch_geo_sample_detailed_metadata(self, _):  # only the capability check
            raise NotImplementedError

        def fetch_samples(self, _):
            return []

        def fetch_supplementary_files(self, _):
            return SimpleNamespace(
                files=[SimpleNamespace(url=f"{base}/{n}") for n in names]
            )

    c = SeqoutCounts("E-GEAD-1", client=Fake(), cache_dir=tmp_path)
    assert [u.label for u in c.units(preferred_only=False)] == ["pbmc.h5ad"]

    # the per-file URL answers 404, so the member comes out of the archive
    with zipfile.ZipFile(tmp_path / "E-GEAD-1.processed.zip", "w") as zf:
        zf.writestr("processed/pbmc.h5ad", b"payload")
    dest = tmp_path / "pbmc.h5ad"
    with zipfile.ZipFile(tmp_path / "E-GEAD-1.raw.zip", "w") as zf:
        zf.writestr("a.gpr", b"raw")
    c._unzip_gea({f"{base}/pbmc.h5ad": dest, f"{base}/a.gpr": tmp_path / "a.gpr"})
    assert dest.read_bytes() == b"payload"
    assert (tmp_path / "a.gpr").read_bytes() == b"raw"

    with pytest.raises(SeqoutError, match="neither"):
        c._unzip_gea({f"{base}/absent.h5ad": tmp_path / "absent.h5ad"})

    # a truncated archive is removed, so the next call downloads it again
    dest.unlink()
    (tmp_path / "E-GEAD-1.processed.zip").write_bytes(b"not a zip")
    with pytest.raises(zipfile.BadZipFile):
        c._unzip_gea({f"{base}/pbmc.h5ad": dest})
    assert not (tmp_path / "E-GEAD-1.processed.zip").exists()


def test_pool_counts_binds_studies_and_names_the_study_of_each_cell(monkeypatch):
    ad = pytest.importorskip("anndata")

    def study(genes, cells, sample=None):
        obs = pd.DataFrame({"label": "T"}, index=cells)
        if sample is not None:
            obs["sample"] = sample
        var = pd.DataFrame({"symbol": [g.upper() for g in genes]}, index=genes)
        return ad.AnnData(np.ones((len(cells), len(genes))), obs=obs, var=var)

    parts = {
        "GSE1": study(["g1", "g2", "g3"], ["a", "b"], sample=["GSM1", "GSM2"]),
        "E-MTAB-1": study(["g2", "g3", "g4"], ["a"]),
    }

    class Fake:
        def __init__(self, accession, cache_dir=None, **_):
            # each study reads from its own directory
            assert cache_dir.name == accession
            self.accession = accession

        def anndata(self, *, genes=None, **_):
            a = parts[self.accession]
            if genes is None:
                return a
            return a[:, a.var_names.isin(genes) | a.var["symbol"].isin(genes)].copy()

    monkeypatch.setattr(counts_module, "SeqoutCounts", Fake)
    out = pool_counts(["GSE1", "E-MTAB-1"], cache_dir="x")
    assert sorted(out.var_names) == ["g2", "g3"]
    assert list(out.obs["dataset"]) == ["GSE1", "GSE1", "E-MTAB-1"]
    assert list(out.obs["sample"].fillna("-")) == ["GSM1", "GSM2", "-"]
    assert out.n_obs == 3

    # a gene name is in var_names or in a column of var
    one = pool_counts(["GSE1", "E-MTAB-1"], genes=["G2", "g3"], cache_dir="x")
    assert sorted(one.var_names) == ["g2", "g3"]
    # a generator is not spent on the first study
    two = pool_counts(["GSE1", "E-MTAB-1"], genes=iter(["g2"]), cache_dir="x")
    assert list(two.var_names) == ["g2"]


def test_keep_genes_reads_names_and_text_columns_of_var():
    cm = _matrix(np.arange(6).reshape(3, 2))
    cm.var["symbol"] = ["CD3E", "MS4A1"]
    kept = counts_module._keep_genes(cm, {"MS4A1"})
    assert list(kept.var.index) == ["g2"]
    assert kept.X.tolist() == [[1], [3], [5]]
    assert counts_module._keep_genes(cm, {"g1"}).shape == (3, 1)
    with pytest.raises(ValueError, match="none of the requested"):
        counts_module._keep_genes(cm, {"nope"})


def _unindexed_study(tmp_path):
    import gzip

    path = tmp_path / "GSM1_fragments.tsv.gz"
    path.write_bytes(
        gzip.compress(b"chr2\t500\t600\tAAAC\t1\nchr1\t200\t300\tCCCG\t1\n")
    )
    c = SeqoutCounts("GSE1", cache_dir=tmp_path)
    c._files = [SuppFile(f"{FTP}/{path.name}", Role.Skip, "GSM1")]
    return c


def test_fragments_download_indexes_a_file_with_no_deposited_index(tmp_path):
    pytest.importorskip("pysam")
    frags = _unindexed_study(tmp_path).fragments(download=True)
    assert list(frags["indexed"]) == [True]
    path = frags["path"].iloc[0]
    assert path.name == "GSM1_fragments.tsv.sorted.gz"
    assert Path(f"{path}.tbi").exists()
    assert not (tmp_path / "GSM1_fragments.tsv.sorted").exists()


def test_fragments_index_false_downloads_without_indexing(tmp_path):
    frags = _unindexed_study(tmp_path).fragments(download=True, index=False)
    assert list(frags["indexed"]) == [False]
    assert frags["path"].iloc[0] == tmp_path / "GSM1_fragments.tsv.gz"
    assert not list(tmp_path.glob("*.tbi"))


def test_fragments_without_pysam_download_and_warn(monkeypatch, tmp_path, caplog):
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a: None if name == "pysam" else real(name, *a),
    )
    with caplog.at_level("WARNING"):
        frags = _unindexed_study(tmp_path).fragments(download=True)
    assert "pysam" in caplog.text
    assert list(frags["indexed"]) == [False]
    assert frags["path"].iloc[0].name == "GSM1_fragments.tsv.gz"


def test_fragments_index_skips_indexed_and_missing_files(monkeypatch):
    import seqout.counts as counts_mod

    def boom(_path):
        pytest.fail("index_fragments must not be called")

    monkeypatch.setattr(counts_mod, "index_fragments", boom)
    out = pd.DataFrame(
        {
            "indexed": [True, False, False],
            "path": [Path("/no/such/a.gz"), Path("/no/such/b.gz"), None],
        }
    )
    pd.testing.assert_frame_equal(SeqoutCounts._index_fragments_frame(out), out)


def test_anndata_fragments_true_indexes_the_download(tmp_path):
    import gzip

    pytest.importorskip("anndata")
    pytest.importorskip("scipy")
    pytest.importorskip("pysam")
    (tmp_path / "GSM1_matrix.mtx.gz").write_bytes(
        gzip.compress(
            b"%%MatrixMarket matrix coordinate integer general\n1 2 2\n1 1 5\n1 2 8\n"
        )
    )
    (tmp_path / "GSM1_barcodes.tsv.gz").write_bytes(gzip.compress(b"AAAC-1\nCCCG-1\n"))
    (tmp_path / "GSM1_features.tsv.gz").write_bytes(
        gzip.compress(b"G1\tSOX2\tGene Expression\n")
    )
    (tmp_path / "GSM1_atac_fragments.tsv.gz").write_bytes(
        gzip.compress(b"chr2\t500\t600\tAAAC-1\t1\nchr1\t200\t300\tCCCG-1\t1\n")
    )
    c = SeqoutCounts("GSE1", cache_dir=tmp_path, feature_type=None)
    c._files = [
        SuppFile(f"{FTP}/{n}", classify(n), "GSM1")
        for n in (
            "GSM1_matrix.mtx.gz",
            "GSM1_barcodes.tsv.gz",
            "GSM1_features.tsv.gz",
            "GSM1_atac_fragments.tsv.gz",
        )
    ]
    adata = c.anndata(fragments=True)
    (rec,) = adata.uns["seqout"]["fragments"]
    assert rec["indexed"] is True
    assert rec["path"].endswith("GSM1_atac_fragments.tsv.sorted.gz")
    assert Path(f"{rec['path']}.tbi").exists()


def _annotated_study(tmp_path, *, meta=True):
    """Fragments with two cells and a background barcode, and a series table."""
    import gzip

    frags = tmp_path / "GSM1_fragments.tsv.gz"
    frags.write_bytes(
        gzip.compress(
            b"chr1\t100\t200\tACGTACGTACGTAA\t1\n"
            b"chr1\t300\t400\tTTTTGGGGCCCCAA\t1\n"
            b"chr2\t100\t200\tACGTACGTACGTAA\t1\n"
            b"chr2\t500\t600\tGGGGAAAACCCCTT\t1\n"
        )
    )
    table = tmp_path / "GSE1_metadata.tsv.gz"
    # GSE184462 names a cell "<library>+<barcode>"
    table.write_bytes(
        gzip.compress(
            b"cellID\tcell type\n"
            b"muscle_1+ACGTACGTACGTAA\tmyocyte\n"
            b"muscle_1+GGGGAAAACCCCTT\tfibroblast\n"
            b"heart_1+CCCCAAAAGGGGTT\tcardiomyocyte\n"
        )
    )
    c = SeqoutCounts("GSE1", cache_dir=tmp_path)
    c._files = [SuppFile(f"{FTP}/{frags.name}", Role.Skip, "GSM1")]
    c._units = [
        Unit(
            "GSE1_RAW.tar",
            "tar",
            [],
            metadata_files=[SuppFile(f"{FTP}/{table.name}", Role.Skip)] if meta else [],
        )
    ]
    return c


def test_fragments_download_annotates_the_cells_a_table_names(tmp_path):
    frags = _annotated_study(tmp_path).fragments(download=True, index=False)
    cells = frags["cells"].iloc[0]
    assert list(cells.index) == ["ACGTACGTACGTAA", "GGGGAAAACCCCTT"]
    assert list(cells["cell type"]) == ["myocyte", "fibroblast"]


def test_fragments_without_a_table_give_no_cells(tmp_path):
    frags = _annotated_study(tmp_path, meta=False).fragments(download=True, index=False)
    assert frags["cells"].iloc[0] is None


def test_fragments_listing_has_no_cells_column(tmp_path):
    assert "cells" not in _annotated_study(tmp_path).fragments().columns


@pytest.mark.parametrize("tools", [True, False])
def test_fragment_barcodes_are_distinct_in_file_order(monkeypatch, tmp_path, tools):
    import gzip

    from seqout import counts_tabix

    if not tools:
        monkeypatch.setattr(counts_tabix.shutil, "which", lambda _name: None)
    path = tmp_path / "f.tsv.gz"
    path.write_bytes(
        gzip.compress(
            b"# id=CellRanger\nchr1\t1\t2\tBBB\t1\nchr1\t3\t4\tAAA\t1\n"
            b"chr2\t1\t2\tBBB\t1\n"
        )
    )
    assert counts_tabix.fragment_barcodes(path) == ["BBB", "AAA"]
