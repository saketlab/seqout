"""Multi-unit archives, droplet sidecar joins, integrity checks, combine audit."""

from __future__ import annotations

import gzip
import logging
import sys
import tarfile
import types
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pytest

from seqout.counts import (
    SeqoutCounts,
    _use_gene_names,
    bind_counts,
    pool_counts,
    to_count_data,
    to_deseq2,
    to_edger,
)
from seqout.counts_audit import (
    classify_feature_namespace,
    combine_audit,
    gene_provenance,
)
from seqout.counts_model import CountData, CountMatrix, SuppFile
from seqout.counts_names import classify
from seqout.exception import SeqoutError
from seqout.helpers import _check_integrity_or_retry, check_file_integrity

if TYPE_CHECKING:
    from pathlib import Path


def _mk_bc(i: int, prefix: str = "") -> str:
    alph = "ACGT"
    seq = "".join(alph[(i >> (2 * k)) & 3] for k in range(16))
    return f"{prefix}{seq}-1"


def _write_gz(path: Path, lines: list[str]) -> Path:
    path.write_bytes(gzip.compress(("\n".join(lines) + "\n").encode()))
    return path


def _write_triplet(
    dest: Path,
    stem: str,
    genes: list[str],
    cells: list[str],
    val: int = 1500,
    *,
    gz: bool = True,
) -> list[Path]:
    mtx_lines = [
        "%%MatrixMarket matrix coordinate integer general",
        f"{len(genes)} {len(cells)} {len(cells)}",
        *(f"{(i % len(genes)) + 1} {i + 1} {val}" for i in range(len(cells))),
    ]
    feat_lines = [f"{g}\t{g}\tGene Expression" for g in genes]
    if gz:
        p_mtx = _write_gz(dest / f"{stem}_matrix.mtx.gz", mtx_lines)
        p_bc = _write_gz(dest / f"{stem}_barcodes.tsv.gz", cells)
        p_ft = _write_gz(dest / f"{stem}_features.tsv.gz", feat_lines)
    else:
        p_mtx = dest / f"{stem}_matrix.mtx"
        p_bc = dest / f"{stem}_barcodes.tsv"
        p_ft = dest / f"{stem}_features.tsv"
        p_mtx.write_text("\n".join(mtx_lines) + "\n")
        p_bc.write_text("\n".join(cells) + "\n")
        p_ft.write_text("\n".join(feat_lines) + "\n")
    return [p_mtx, p_bc, p_ft]


def _make_cm(
    genes: list[str],
    cells: list[str],
    *,
    val: float = 1500.0,
    obs: pd.DataFrame | None = None,
    accession: str = "GSM1",
    gene_name_failed: bool = False,
    sidecar_joins: list[dict[str, Any]] | None = None,
) -> CountMatrix:
    sparse = pytest.importorskip("scipy.sparse")
    mat = np.zeros((len(cells), len(genes)), dtype=float)
    for i in range(len(cells)):
        mat[i, i % len(genes)] = val
    x = sparse.csr_matrix(mat)
    obs_df = (
        pd.DataFrame(index=pd.Index(cells))
        if obs is None
        else obs.set_axis(pd.Index(cells), axis="index")
    )
    var_df = pd.DataFrame(index=pd.Index(genes))
    return CountMatrix(
        X=x,
        obs=obs_df,
        var=var_df,
        kind="single_cell",
        fmt="10x_mtx",
        accession=accession,
        source=f"{accession}_matrix.mtx.gz",
        evidence=["synthetic"],
        sidecar_joins=list(sidecar_joins or []),
        gene_name_failed=gene_name_failed,
    )


def _local_counts(
    accession: str,
    supp_files: list[SuppFile],
    cache_dir: Path,
    *,
    design: pd.DataFrame | None = None,
) -> SeqoutCounts:
    c = SeqoutCounts(
        accession,
        cache_dir=cache_dir,
        progress=False,
        sample_metadata=design is not None,
    )
    c._files = supp_files
    c._design = design if design is not None else pd.DataFrame()
    c._samples = []
    return c


# Multi-unit .tar.gz archives + study-level sample sidecars


def test_multiunit_tar_manifest_filter_and_combine(tmp_path: Path) -> None:
    pytest.importorskip("scipy")
    pytest.importorskip("anndata")

    stage = tmp_path / "stage"
    stage.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()

    genes = ["TP53", "ACTB", "GAPDH", "CD3D", "MS4A1"]
    members: list[Path] = []
    for name, offset in (("HN1", 1), ("HN2", 101), ("HN7", 201)):
        sub = stage / name
        sub.mkdir()
        cells = [_mk_bc(offset + i) for i in range(6)]
        members.extend(_write_triplet(sub, name, genes, cells, val=1500, gz=True))

    tar_path = tmp_path / "GSE234933_MGH_HNSCC_gex_raw_counts.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for p in members:
            tf.add(p, arcname=p.relative_to(stage).as_posix())

    sample_ann = _write_gz(
        tmp_path / "GSE234933_MGH_HNSCC_sample_annotation.txt.gz",
        [
            "Sample\tSex\tAge\tHPV-Status\tOriginal anatomic site",
            "HN1\tMale\t61\tNegative\tOral cavity",
            "HN2\tFemale\t54\tPositive\tOropharynx",
            "HN7\tMale\t68\tNegative\tOral cavity",
        ],
    )

    supp = [
        SuppFile(tar_path.as_uri(), classify(tar_path.name), None),
        SuppFile(sample_ann.as_uri(), classify(sample_ann.name), None),
    ]
    u = _local_counts("GSE234933", supp, cache)

    mf = u.manifest(expand_tar=True)
    assert len(mf) == 3
    assert set(mf["sample"]) == {"HN1", "HN2", "HN7"}
    assert "HPV-Status" in mf.columns
    assert "Original anatomic site" in mf.columns
    by_s = mf.set_index("sample")
    assert by_s.loc["HN1", "HPV-Status"] == "Negative"
    assert by_s.loc["HN2", "HPV-Status"] == "Positive"

    extract_dir = cache / f"{tar_path.name}.extracted"
    assert (extract_dir / ".tar_members.txt").exists()
    assert not (extract_dir / "HN2" / "HN2_matrix.mtx.gz").exists()

    sub = u.matrices(
        sample=lambda df: (
            (df["HPV-Status"] == "Negative")
            & (df["Original anatomic site"] == "Oral cavity")
        )
    )
    assert len(sub) == 2
    assert {cm.member_id for cm in sub.values()} == {"HN1", "HN7"}
    assert not (extract_dir / "HN2" / "HN2_matrix.mtx.gz").exists()
    assert (extract_dir / "HN1" / "HN1_matrix.mtx.gz").exists()
    assert (extract_dir / "HN7" / "HN7_matrix.mtx.gz").exists()
    for cm in sub.values():
        assert (cm.obs["HPV-Status"] == "Negative").all()
        assert (cm.obs["Original anatomic site"] == "Oral cavity").all()

    assert len(u.matrices(sample=["HN1", "HN7"])) == 2
    assert len(u.matrices(sample=mf[mf["HPV-Status"] == "Negative"])) == 2

    with pytest.raises(ValueError, match="3 units"):
        u.matrix()

    first_cm = u.matrix(sample="first")
    assert first_cm.obs.shape[0] == 6

    adata = u.anndata()
    assert adata.n_obs == 18
    assert "seqout_combine_report" in adata.uns
    assert adata.uns["seqout_combine_report"]["n_units_combined"] == 3


# Unfiltered droplets + multi-sample sidecar + annotated_only


def test_unfiltered_droplet_sidecar_and_annotated_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("scipy")
    pytest.importorskip("anndata")

    stage = tmp_path / "stage"
    stage.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()

    genes = ["TP53", "ACTB", "GAPDH", "CD3D"]
    bc_hn1 = [_mk_bc(i) for i in range(1, 151)]
    bc_hn7 = [_mk_bc(i) for i in range(501, 651)]

    def write_unfiltered(sub_dir: Path, stem: str, bcs: list[str]) -> list[Path]:
        sub_dir.mkdir()
        mtx_lines = [
            "%%MatrixMarket matrix coordinate integer general",
            f"{len(genes)} {len(bcs)} {len(bcs)}",
            *(
                f"{(i % len(genes)) + 1} {i + 1} {2000 if i < 4 else 2}"
                for i in range(len(bcs))
            ),
        ]
        feat_lines = [f"{g}\t{g}\tGene Expression" for g in genes]
        return [
            _write_gz(sub_dir / f"{stem}_matrix.mtx.gz", mtx_lines),
            _write_gz(sub_dir / f"{stem}_barcodes.tsv.gz", bcs),
            _write_gz(sub_dir / f"{stem}_features.tsv.gz", feat_lines),
        ]

    members = write_unfiltered(stage / "HN1", "HN1", bc_hn1) + write_unfiltered(
        stage / "HN7", "HN7", bc_hn7
    )
    tar_path = tmp_path / "GSE234933_gex_raw_counts.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for p in members:
            tf.add(p, arcname=p.relative_to(stage).as_posix())

    # 108 rows: unscoped, 5% needs 6 matches and HN1 has 4
    cell_lines = ["sample_barcode\tsample\tmajor_state\tminor_state"]
    for i in range(4):
        cell_lines.append(f"HN1_{bc_hn1[i]}\tHN1\tT_cell\tCD8_{i}")
        cell_lines.append(f"HN7_{bc_hn7[i]}\tHN7\tMyeloid\tMacro_{i}")
    cell_lines.extend(
        f"HN{s}_{_mk_bc(1000 + s * 100 + j)}\tHN{s}\tOther\tSub"
        for s in range(2, 7)
        for j in range(20)
    )

    cell_ann = _write_gz(tmp_path / "GSE234933_cell_annotation.txt.gz", cell_lines)
    sample_ann = _write_gz(
        tmp_path / "GSE234933_sample_annotation.txt.gz",
        [
            "Sample\tHPV-Status\tOriginal anatomic site",
            "HN1\tNegative\tOral cavity",
            "HN7\tNegative\tOral cavity",
        ],
    )
    supp = [
        SuppFile(tar_path.as_uri(), classify(tar_path.name), None),
        SuppFile(cell_ann.as_uri(), classify(cell_ann.name), None),
        SuppFile(sample_ann.as_uri(), classify(sample_ann.name), None),
    ]
    u = _local_counts("GSE234933", supp, cache)

    with caplog.at_level(logging.INFO, logger="seqout.counts"):
        cm_all = u.matrix(sample="HN1", annotated_only=False)
    assert cm_all.obs.shape[0] == 150
    assert cm_all.obs["major_state"].notna().sum() == 4
    assert cm_all.obs["major_state"].isna().sum() == 146
    assert (cm_all.obs["HPV-Status"] == "Negative").all()
    assert (cm_all.obs["Original anatomic site"] == "Oral cavity").all()
    assert any("annotated_only=True" in rec.message for rec in caplog.records)
    assert len(cm_all.sidecar_joins) >= 2

    cm_filt = u.matrix(sample="HN1", annotated_only=True)
    assert cm_filt.obs.shape[0] == 4
    assert cm_filt.obs["major_state"].notna().all()
    assert (cm_filt.obs["major_state"] == "T_cell").all()

    adata = u.anndata(annotated_only=True)
    assert adata.n_obs == 8
    rep = adata.uns["seqout_combine_report"]
    assert len(rep["units"]["sidecar_joins"]) >= 4


# Archive integrity & refuse silent partial assembly


def test_file_integrity_and_retry_helper(tmp_path: Path) -> None:
    good = _write_gz(tmp_path / "good.mtx.gz", ["%%MatrixMarket", "1 1 1"])
    assert check_file_integrity(good) is None

    raw = good.read_bytes()
    bad = tmp_path / "bad.mtx.gz"
    bad.write_bytes(raw[: max(6, len(raw) - 8)])
    err = check_file_integrity(bad)
    assert err is not None
    assert "gzip" in err.lower()

    html = tmp_path / "err.tsv.gz"
    html.write_text("<html><body>503 Service Unavailable</body></html>")
    err_html = check_file_integrity(html)
    assert err_html is not None
    assert "html" in err_html.lower()

    empty = tmp_path / "empty.mtx.gz"
    empty.write_bytes(b"")
    err_empty = check_file_integrity(empty)
    assert err_empty is not None
    assert "empty" in err_empty.lower()

    dest = tmp_path / "retry.mtx.gz"
    dest.write_bytes(raw[: max(6, len(raw) - 8)])
    calls: list[str] = []

    def good_fetch(url: str, target: Path) -> None:
        calls.append(url)
        target.write_bytes(raw)

    _check_integrity_or_retry("ftp://example.org/retry.mtx.gz", dest, good_fetch, None)
    assert len(calls) == 1
    assert calls[0].startswith("https://")
    assert check_file_integrity(dest) is None

    dest2 = tmp_path / "still_bad.mtx.gz"
    dest2.write_bytes(raw[: max(6, len(raw) - 8)])

    def bad_fetch(_url: str, target: Path) -> None:
        target.write_bytes(raw[: max(6, len(raw) - 8)])

    with pytest.raises(SeqoutError, match="failed integrity check after retry"):
        _check_integrity_or_retry(
            "https://example.org/bad.mtx.gz", dest2, bad_fetch, None
        )
    assert not dest2.exists()


def test_refuse_partial_assembly_and_skip_failed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("scipy")
    pytest.importorskip("anndata")

    cache = tmp_path / "cache"
    cache.mkdir()
    genes = ["TP53", "ACTB", "GAPDH"]
    p1 = _write_triplet(tmp_path, "GSM1", genes, [_mk_bc(1), _mk_bc(2)], val=1500)
    p2 = _write_triplet(tmp_path, "GSM2", genes, [_mk_bc(3), _mk_bc(4)], val=1500)

    # truncate GSM2
    raw_m2 = p2[0].read_bytes()
    p2[0].write_bytes(raw_m2[: max(6, len(raw_m2) - 10)])

    supp = [SuppFile(p.as_uri(), classify(p.name), "GSM1") for p in p1] + [
        SuppFile(p.as_uri(), classify(p.name), "GSM2") for p in p2
    ]
    u = _local_counts("GSE215403", supp, cache)

    # the error names the unit and its cache path
    with pytest.raises(
        SeqoutError,
        match=r"(?s)Refusing partial cohort assembly.*GSM2.*GSM2_matrix\.mtx\.gz",
    ):
        u.anndata()

    with caplog.at_level(logging.WARNING, logger="seqout"):
        adata = u.anndata(skip_failed=True)
    assert adata.n_obs == 2
    assert any("Skipping 1 of 2 unreadable unit" in r.message for r in caplog.records)
    rep = adata.uns["seqout_combine_report"]
    assert rep["n_units_requested"] == 2
    assert rep["n_units_combined"] == 1
    assert rep["n_units_failed"] == 1
    assert rep["units"]["failed"]["unit"].tolist() == ["GSM2"]
    assert any("Partial cohort: combined 1/2" in w for w in rep["warnings"])


# Pre-combine cohort compatibility & provenance audit


def test_audit_a_namespaces_and_mismatch() -> None:
    # GRCh38-like: 75% HGNC, 25% ENSG fallback
    grch38_like = [f"GENE{i}" for i in range(75)] + [f"ENSG{i:011d}" for i in range(25)]
    assert classify_feature_namespace(grch38_like) == "HGNC symbol"
    assert (
        classify_feature_namespace(
            [
                "Actb",
                "Gapdh",
                "B2m",
                "C1qa",
                "H2-Ab1",
                "Gm42418",
                "0610005C13Rik",
                "mt-Nd1",
            ]
        )
        == "MGI symbol"
    )
    assert (
        classify_feature_namespace([f"ENSG{i:011d}" for i in range(10)])
        == "Ensembl ENSG"
    )
    assert (
        classify_feature_namespace([f"ENSG{i:011d}.2" for i in range(10)])
        == "Ensembl ENSG (versioned)"
    )

    m_ens = _make_cm(
        [f"ENSG{i:011d}" for i in range(20)],
        [f"C{i}" for i in range(5)],
        accession="StudyA",
    )
    m_sym = _make_cm(
        [
            "TP53",
            "ACTB",
            "GAPDH",
            "CD3D",
            "MS4A1",
            "EGFR",
            "KRAS",
            "MYC",
            "PTPRC",
            "NKG7",
        ],
        [f"D{i}" for i in range(5)],
        accession="StudyB",
    )
    rep = combine_audit({"StudyA": m_ens, "StudyB": m_sym}, quiet=True)
    assert rep["features"]["namespace_mismatch"] is True
    assert rep["features"]["namespaces"] == {
        "StudyA": "Ensembl ENSG",
        "StudyB": "HGNC symbol",
    }
    assert any("Feature namespace mismatch" in w for w in rep["warnings"])

    m_fail = _make_cm(
        [f"ENSG{i:011d}" for i in range(10)],
        [f"E{i}" for i in range(5)],
        accession="StudyFail",
        gene_name_failed=True,
    )
    rep_fail = combine_audit({"StudyFail": m_fail, "StudyB": m_sym}, quiet=True)
    assert rep_fail["features"]["gene_name_resolution_failed"] == ["StudyFail"]
    assert any(
        "Gene-name resolution incomplete or failed" in w for w in rep_fail["warnings"]
    )


def test_audit_b_feature_drop_and_duplicate_symbols() -> None:
    g1 = [f"GENE{i}" for i in range(1, 21)] + [
        "TP53",
        "TP53.1",
        "AC004556.1",
        "AC004556.2",
    ]
    g2 = [f"GENE{i}" for i in range(1, 16)] + ["TP53", "AC004556.1", "AC004556.2"]
    m1 = _make_cm(g1, [f"C{i}" for i in range(4)], accession="U1")
    m2 = _make_cm(g2, [f"D{i}" for i in range(4)], accession="U2")

    rep = combine_audit({"U1": m1, "U2": m2}, join="inner", quiet=True)
    assert rep["features"]["n_intersection"] == 18
    assert rep["features"]["n_union"] == 24
    assert any("drops >10% of features" in w for w in rep["warnings"])
    per_u = rep["features"]["per_unit"].set_index("unit")
    assert int(per_u.loc["U1", "n_dropped"]) == 6
    # TP53.1 is a collision; clones AC004556.1/.2 are not
    assert int(per_u.loc["U1", "n_duplicate_symbols"]) == 1


def test_audit_c_and_d_metadata_drift_and_unavailable() -> None:
    genes = ["TP53", "ACTB", "GAPDH", "CD3D"]
    m1 = _make_cm(
        genes,
        [f"C{i}" for i in range(4)],
        obs=pd.DataFrame(
            {
                "Sex": ["Male"] * 4,
                "donor": ["P1"] * 4,
                "library_id": ["L1"] * 4,
                "tissue": ["Lung"] * 4,
                "cell_type": ["T"] * 4,
            }
        ),
        accession="U1",
    )
    m2 = _make_cm(
        genes,
        [f"D{i}" for i in range(4)],
        obs=pd.DataFrame(
            {
                "gender": ["Female"] * 4,
                "patient": ["P2"] * 4,
                "batch": ["B2"] * 4,
                "tissue": ["Lung"] * 4,
                "CellType": ["B"] * 4,
            }
        ),
        accession="U2",
    )
    rep = combine_audit({"U1": m1, "U2": m2}, quiet=True)
    assert "tissue" in rep["metadata"]["matched"]["column"].tolist()
    assert set(rep["metadata"]["naming_drift"]["axis"]) == {
        "donor",
        "batch",
        "sex",
        "celltype",
    }
    assert any("Metadata naming drift for sex" in w for w in rep["warnings"])
    assert any("Metadata naming drift for donor" in w for w in rep["warnings"])
    assert any("Metadata naming drift for batch" in w for w in rep["warnings"])
    assert {"disease", "age", "platform"} <= set(rep["metadata"]["unavailable"])

    # no batch or donor at all
    m3 = _make_cm(
        genes, [f"E{i}" for i in range(4)], obs=pd.DataFrame({"tissue": ["Liver"] * 4})
    )
    m4 = _make_cm(
        genes, [f"F{i}" for i in range(4)], obs=pd.DataFrame({"tissue": ["Liver"] * 4})
    )
    rep_miss = combine_audit({"U3": m3, "U4": m4}, quiet=True)
    assert {"donor", "batch"} <= set(rep_miss["metadata"]["unavailable"])
    assert rep_miss["metadata"]["naming_drift"].empty


def test_audit_e_scale_and_value_type_anomalies() -> None:
    genes = ["TP53", "ACTB", "GAPDH", "CD3D"]
    m_raw = _make_cm(genes, [f"C{i}" for i in range(10)], val=4.0, accession="RawDrop")
    m_filt = _make_cm(
        genes, [f"D{i}" for i in range(10)], val=2000.0, accession="FiltCell"
    )
    rep_umi = combine_audit({"RawDrop": m_raw, "FiltCell": m_filt}, quiet=True)
    assert any("Mixed unfiltered droplets" in w for w in rep_umi["warnings"])

    m_norm = _make_cm(
        genes, [f"E{i}" for i in range(10)], val=2.345, accession="NormMat"
    )
    rep_norm = combine_audit({"FiltCell": m_filt, "NormMat": m_norm}, quiet=True)
    assert any("Mixed raw integer counts" in w for w in rep_norm["warnings"])


def test_audit_f_stored_in_anndata_uns_and_h5ad_roundtrip(tmp_path: Path) -> None:
    ad = pytest.importorskip("anndata")
    genes = ["TP53", "ACTB", "GAPDH", "CD3D"]
    m1 = _make_cm(
        genes, [f"C{i}" for i in range(4)], obs=pd.DataFrame({"donor": ["D1"] * 4})
    )
    m2 = _make_cm(
        genes, [f"D{i}" for i in range(4)], obs=pd.DataFrame({"donor": ["D2"] * 4})
    )

    adata = bind_counts({"U1": m1, "U2": m2})
    assert "seqout_combine_report" in adata.uns
    rep = adata.uns["seqout_combine_report"]
    assert rep["n_units_combined"] == 2
    assert rep["features"]["n_intersection"] == 4

    h5 = tmp_path / "combined.h5ad"
    adata.write_h5ad(h5)
    back = ad.read_h5ad(h5)
    assert "seqout_combine_report" in back.uns
    assert int(back.uns["seqout_combine_report"]["n_units_combined"]) == 2
    assert int(back.uns["seqout_combine_report"]["features"]["n_intersection"]) == 4


# Per-sample gene-name provenance & cross-sample symbol conflicts


def _write_ensembl_triplet(
    dest: Path,
    stem: str,
    ens_ids: list[str],
    symbols: list[str],
    cells: list[str],
    val: int = 1500,
) -> list[Path]:
    mtx_lines = [
        "%%MatrixMarket matrix coordinate integer general",
        f"{len(ens_ids)} {len(cells)} {len(cells)}",
        *(f"{(i % len(ens_ids)) + 1} {i + 1} {val}" for i in range(len(cells))),
    ]
    feat_lines = [
        f"{eid}\t{sym}\tGene Expression"
        for eid, sym in zip(ens_ids, symbols, strict=True)
    ]
    return [
        _write_gz(dest / f"{stem}_matrix.mtx.gz", mtx_lines),
        _write_gz(dest / f"{stem}_barcodes.tsv.gz", cells),
        _write_gz(dest / f"{stem}_features.tsv.gz", feat_lines),
    ]


def test_per_sample_gene_provenance_conflicts_and_h5ad_roundtrip(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    ad = pytest.importorskip("anndata")
    pytest.importorskip("scipy")

    cache = tmp_path / "cache"
    cache.mkdir()
    ens_ids = [
        "ENSG00000141510",
        "ENSG00000141511",
        "ENSG00000012048",
        "ENSG00000184640",
        "ENSG00000999999",
    ]
    # SEPT9 vs SEPTIN9 conflict; TP53 collides; the last id is unmapped
    sym1 = ["TP53", "TP53", "BRCA1", "SEPT9", ""]
    sym2 = ["TP53", "TP53", "BRCA1", "SEPTIN9", ""]
    p1 = _write_ensembl_triplet(tmp_path, "GSM1", ens_ids, sym1, [_mk_bc(1), _mk_bc(2)])
    p2 = _write_ensembl_triplet(tmp_path, "GSM2", ens_ids, sym2, [_mk_bc(3), _mk_bc(4)])
    supp = [SuppFile(p.as_uri(), classify(p.name), "GSM1") for p in p1] + [
        SuppFile(p.as_uri(), classify(p.name), "GSM2") for p in p2
    ]
    u = _local_counts("GSE888888", supp, cache)

    with caplog.at_level(logging.WARNING, logger="seqout.counts_audit"):
        adata = u.anndata(gene_names=True)

    assert any(
        "Cross-sample gene-symbol disagreement" in rec.message for rec in caplog.records
    )
    assert "TP53" in adata.var_names
    assert "TP53-1" in adata.var_names
    assert "ENSG00000999999" in adata.var_names

    ps = gene_provenance(adata, per_sample=True)
    assert len(ps) == 2
    assert set(ps["sample"]) == {"GSM1", "GSM2"}
    assert (ps["original_namespace"] == "Ensembl ENSG").all()
    assert (ps["final_namespace"] == "HGNC symbol").all()
    assert (ps["source"] == "file_column:gene_name").all()
    assert (ps["n_features"] == 5).all()
    assert (ps["n_mapped"] == 4).all()
    assert (ps["n_unmapped"] == 1).all()
    assert (ps["n_collisions"] == 1).all()

    prov = gene_provenance(adata)
    conflicts = prov["symbol_conflicts"]
    assert len(conflicts) == 1
    assert conflicts["gene_id"].iloc[0] == "ENSG00000184640"
    assert "SEPT9" in conflicts["symbols"].iloc[0]
    assert "SEPTIN9" in conflicts["symbols"].iloc[0]
    assert len(prov["features"]) == 5
    assert prov["features"]["status"].tolist() == [
        "mapped",
        "mapped",
        "mapped",
        "mapped",
        "unmapped",
    ]

    one = u.anndata(sample="GSM1", gene_names=True)
    ps_one = gene_provenance(one, per_sample=True)
    assert len(ps_one) == 1
    assert ps_one["source"].iloc[0] == "file_column:gene_name"

    raw_ids = u.anndata(gene_names=False)
    ps_ids = gene_provenance(raw_ids, per_sample=True)
    assert (ps_ids["source"] == "kept_ids").all()
    assert (ps_ids["final_namespace"] == "Ensembl ENSG").all()

    h5 = tmp_path / "gene_prov.h5ad"
    adata.write_h5ad(h5)
    back = ad.read_h5ad(h5)
    assert "seqout_gene_provenance" in back.uns
    assert len(back.uns["seqout_gene_provenance"]["per_sample"]) == 2
    assert len(back.uns["seqout_gene_provenance"]["symbol_conflicts"]) == 1


# Generic counts + metadata helper (CountData / to_count_data)


def test_count_data_helper_validation_and_orientations(tmp_path: Path) -> None:
    pytest.importorskip("anndata")
    pytest.importorskip("scipy")

    genes = ["ENSG00000141510", "ENSG00000012048", "ENSG00000139618", "ENSG00000146648"]
    samples = ["GSM1", "GSM2", "GSM3", "GSM4"]
    counts_arr = np.array(
        [
            [50, 80, 30, 1],
            [60, 90, 40, 1],
            [120, 200, 15, 1],
            [140, 220, 25, 1],
        ],
        dtype=float,
    )
    obs = pd.DataFrame(
        {"condition": ["ctrl", "ctrl", "treated", "treated"]},
        index=pd.Index(samples),
    )
    var = pd.DataFrame(
        {"gene_name": ["TP53", "BRCA1", "BRCA2", "EGFR"]},
        index=pd.Index(genes),
    )
    cm = CountMatrix(
        X=counts_arr,
        obs=obs,
        var=var,
        kind="bulk",
        fmt="table",
        accession="GSE135251",
        source="counts.tsv",
        evidence=["bulk"],
    )

    dat = cm.to_count_data(min_counts=10, integer=True)
    assert isinstance(dat, CountData)
    assert dat.counts.shape == (4, 3)
    assert list(dat.counts.index) == samples
    assert list(dat.metadata.index) == samples
    assert list(dat.counts.columns) == genes[:3]
    assert list(dat.features.index) == genes[:3]
    assert (dat.counts.dtypes == np.int64).all()
    assert gene_provenance(dat, per_sample=True).shape[0] == 1

    dat_t = to_count_data(cm, min_counts=10, integer=True, genes_by_samples=True)
    assert dat_t.counts.shape == (3, 4)
    assert list(dat_t.counts.columns) == samples
    assert list(dat_t.counts.index) == genes[:3]

    cache = tmp_path / "cache"
    cache.mkdir()
    p1 = _write_ensembl_triplet(
        tmp_path, "GSM1", genes, ["TP53", "BRCA1", "BRCA2", "EGFR"], [_mk_bc(1)], val=50
    )
    p2 = _write_ensembl_triplet(
        tmp_path, "GSM2", genes, ["TP53", "BRCA1", "BRCA2", "EGFR"], [_mk_bc(2)], val=80
    )
    supp = [SuppFile(p.as_uri(), classify(p.name), "GSM1") for p in p1] + [
        SuppFile(p.as_uri(), classify(p.name), "GSM2") for p in p2
    ]
    u = _local_counts("GSE135251", supp, cache)
    cd = u.count_data(integer=True)
    assert isinstance(cd, CountData)
    assert cd.counts.shape == (2, 4)
    assert list(cd.counts.columns) == ["TP53", "BRCA1", "BRCA2", "EGFR"]
    assert list(cd.counts.index) == list(cd.metadata.index)
    assert cd.combine_report is not None
    assert len(gene_provenance(cd, per_sample=True)) == 2

    cm_frac = CountMatrix(
        X=counts_arr + 0.4,
        obs=obs,
        var=var,
        kind="bulk",
        fmt="table",
        accession="GSE135251",
        source="counts.tsv",
        evidence=["bulk"],
    )
    with pytest.raises(ValueError, match="fractional values"):
        to_count_data(cm_frac, integer=True)
    rounded = to_count_data(cm_frac, round_counts=True)
    assert (rounded.counts.dtypes == np.int64).all()

    neg = counts_arr.copy()
    neg[0, 0] = -3.0
    cm_neg = CountMatrix(
        X=neg,
        obs=obs,
        var=var,
        kind="bulk",
        fmt="table",
        accession="GSE135251",
        source="counts.tsv",
        evidence=["bulk"],
    )
    with pytest.raises(ValueError, match="negative values"):
        to_count_data(cm_neg, round_counts=True)


def test_to_deseq2_and_to_edger_wrappers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("anndata")
    pytest.importorskip("scipy")

    genes = ["ENSG00000141510", "ENSG00000012048", "ENSG00000139618", "ENSG00000146648"]
    samples = ["GSM1", "GSM2", "GSM3", "GSM4"]
    counts_arr = np.array(
        [
            [50, 80, 30, 1],
            [60, 90, 40, 1],
            [120, 200, 15, 1],
            [140, 220, 25, 1],
        ],
        dtype=float,
    )
    obs = pd.DataFrame(
        {"condition": ["ctrl", "ctrl", "treated", "treated"]},
        index=pd.Index(samples),
    )
    var = pd.DataFrame(
        {"gene_name": ["TP53", "BRCA1", "BRCA2", "EGFR"]},
        index=pd.Index(genes),
    )
    cm = CountMatrix(
        X=counts_arr,
        obs=obs,
        var=var,
        kind="bulk",
        fmt="table",
        accession="GSE135251",
        source="counts.tsv",
        evidence=["bulk"],
    )

    class FakeDDS:
        def __init__(self, *, adata: Any, design: str, **_kw: Any) -> None:
            self.adata = adata
            self.design = design
            self.uns: dict[str, Any] = {}

    fake_pds = types.ModuleType("pydeseq2")
    fake_pds_dds = types.ModuleType("pydeseq2.dds")
    fake_pds_dds.DeseqDataSet = FakeDDS  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pydeseq2", fake_pds)
    monkeypatch.setitem(sys.modules, "pydeseq2.dds", fake_pds_dds)

    dds = cm.to_deseq2(design="~condition", min_counts=10)
    assert isinstance(dds, FakeDDS)
    assert dds.design == "~condition"
    assert dds.adata.shape == (4, 3)
    assert dds.adata.X.dtype == np.int64
    assert gene_provenance(dds, per_sample=True).shape[0] == 1

    dds_cd = cm.to_count_data(min_counts=10).to_deseq2()
    assert isinstance(dds_cd, FakeDDS)
    assert dds_cd.design == "~1"
    dds_fn = to_deseq2(cm.to_anndata(), design="~condition")
    assert isinstance(dds_fn, FakeDDS)
    assert dds_fn.design == "~condition"

    # edgePython wants genes by samples
    def fake_make_dgelist(
        *,
        counts: Any,
        group: Any = None,
        samples: Any = None,
        genes: Any = None,
        **_kw: Any,
    ) -> dict[str, Any]:
        return {
            "counts": counts,
            "group": group,
            "samples": samples,
            "genes": genes,
        }

    fake_ep = types.ModuleType("edgepython")
    fake_ep.make_dgelist = fake_make_dgelist  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "edgepython", fake_ep)

    y = cm.to_edger(group="condition", min_counts=10)
    assert y["counts"].shape == (3, 4)
    assert list(y["counts"].columns) == samples
    assert list(y["group"]) == ["ctrl", "ctrl", "treated", "treated"]
    assert gene_provenance(y, per_sample=True).shape[0] == 1

    # edgePython takes fractional counts
    cm_frac = CountMatrix(
        X=counts_arr + 0.4,
        obs=obs,
        var=var,
        kind="bulk",
        fmt="table",
        accession="GSE135251",
        source="counts.tsv",
        evidence=["bulk"],
    )
    y_frac = to_edger(cm_frac)
    assert y_frac["counts"].shape == (4, 4)

    neg = counts_arr.copy()
    neg[0, 0] = -1.0
    cm_neg = CountMatrix(
        X=neg,
        obs=obs,
        var=var,
        kind="bulk",
        fmt="table",
        accession="GSE135251",
        source="counts.tsv",
        evidence=["bulk"],
    )
    with pytest.raises(ValueError, match="negative values"):
        to_edger(cm_neg)

    cache = tmp_path / "cache"
    cache.mkdir()
    p1 = _write_ensembl_triplet(
        tmp_path, "GSM1", genes, ["TP53", "BRCA1", "BRCA2", "EGFR"], [_mk_bc(1)], val=50
    )
    p2 = _write_ensembl_triplet(
        tmp_path, "GSM2", genes, ["TP53", "BRCA1", "BRCA2", "EGFR"], [_mk_bc(2)], val=80
    )
    supp = [SuppFile(p.as_uri(), classify(p.name), "GSM1") for p in p1] + [
        SuppFile(p.as_uri(), classify(p.name), "GSM2") for p in p2
    ]
    u = _local_counts("GSE135251", supp, cache)
    dds_u = u.deseq2()
    assert dds_u.adata.shape == (2, 4)
    assert list(dds_u.adata.var_names) == ["TP53", "BRCA1", "BRCA2", "EGFR"]
    assert len(gene_provenance(dds_u, per_sample=True)) == 2

    y_u = u.edger()
    assert y_u["counts"].shape == (4, 2)
    assert list(y_u["counts"].index) == ["TP53", "BRCA1", "BRCA2", "EGFR"]
    assert len(gene_provenance(y_u, per_sample=True)) == 2
    assert "seqout_combine_report" in y_u


# Partial cohorts and failed reads are reported at every level


def _truncate(path: Path) -> None:
    raw = path.read_bytes()
    path.write_bytes(raw[: max(6, len(raw) - 10)])


def _supp(sample: str, paths: list[Path]) -> list[SuppFile]:
    return [SuppFile(p.as_uri(), classify(p.name), sample) for p in paths]


def test_modalities_h5mu_annotated_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ad = pytest.importorskip("anndata")
    cells = [_mk_bc(i) for i in range(1, 7)]
    mods = {
        "rna": ad.AnnData(np.arange(12.0).reshape(6, 2), pd.DataFrame(index=cells)),
        "adt": ad.AnnData(np.arange(6.0).reshape(6, 1), pd.DataFrame(index=cells)),
    }
    monkeypatch.setattr("seqout.counts.read_h5mu_modalities", lambda _p: mods)
    mu = tmp_path / "GSM1_multi.h5mu"
    mu.write_bytes(b"stub")
    meta = _write_gz(
        tmp_path / "GSM1_metadata.csv.gz",
        ["barcode,cell_type", f"{cells[1]},B", f"{cells[4]},T"],
    )
    c = _local_counts("GSE1", _supp("GSM1", [mu, meta]), tmp_path / "cache")
    out = c.modalities(annotated_only=True, gene_names=False)
    for a in out.values():
        assert list(a.obs_names) == [cells[1], cells[4]]
        assert a.obs["cell_type"].tolist() == ["B", "T"]
    assert out["rna"].X.tolist() == [[2.0, 3.0], [8.0, 9.0]]


@pytest.mark.parametrize("n_good", [1, 2])
def test_modalities_skip_failed_per_sample(tmp_path: Path, n_good: int) -> None:
    pytest.importorskip("anndata")
    pytest.importorskip("scipy")
    files: list[SuppFile] = []
    bad = f"GSM{n_good + 1}"
    for i in range(1, n_good + 2):
        cells = [_mk_bc(10 * i), _mk_bc(10 * i + 1)]
        for mod, genes in (("rna", ["TP53", "ACTB"]), ("adt", ["CD3", "CD4"])):
            paths = _write_triplet(tmp_path, f"GSM{i}_{mod}", genes, cells)
            files += _supp(f"GSM{i}", paths)
    _truncate(tmp_path / f"{bad}_adt_matrix.mtx.gz")
    c = _local_counts("GSE1", files, tmp_path / "cache")
    with pytest.raises(SeqoutError, match="Refusing partial cohort assembly"):
        c.modalities()
    out = c.modalities(skip_failed=True)
    assert set(out) == {"rna", "adt"}
    assert out["rna"].n_obs == out["adt"].n_obs == 2 * n_good
    rep = out["rna"].uns["seqout_combine_report"]
    assert rep["n_units_failed"] == 1
    assert rep["units"]["failed"]["sample"].tolist() == [bad]


def test_skip_failed_records_a_corrupt_tar(tmp_path: Path) -> None:
    pytest.importorskip("anndata")
    pytest.importorskip("scipy")
    good = _write_triplet(tmp_path, "GSM1", ["TP53", "ACTB"], [_mk_bc(1), _mk_bc(2)])
    inner = tmp_path / "in"
    inner.mkdir()
    tar = tmp_path / "GSM2_matrices.tar.gz"
    with tarfile.open(tar, "w:gz") as tf:
        for p in _write_triplet(inner, "S2", ["TP53", "ACTB"], [_mk_bc(3)]):
            tf.add(p, arcname=p.name)
    _truncate(tar)
    files = _supp("GSM1", good) + _supp("GSM2", [tar])
    c = _local_counts("GSE1", files, tmp_path / "cache")
    with pytest.raises(SeqoutError):
        c.anndata()
    for sample in (None, ["GSM1", "GSM2"]):
        a = c.anndata(sample, skip_failed=True)
        assert a.n_obs == 2
        failed = a.uns["seqout_combine_report"]["units"]["failed"]
        assert failed["sample"].tolist() == ["GSM2"]
    # an unreadable archive does not hide a sample that another one holds
    tar2 = tmp_path / "GSE1_more.tar.gz"
    with tarfile.open(tar2, "w:gz") as tf:
        for p in _write_triplet(inner, "GSM3", ["TP53", "ACTB"], [_mk_bc(4)]):
            tf.add(p, arcname=p.name)
    c2 = _local_counts(
        "GSE1", [*files, SuppFile(tar2.as_uri(), classify(tar2.name))], tmp_path / "c2"
    )
    assert c2.anndata("GSM3", skip_failed=True).n_obs == 1
    with pytest.raises(KeyError, match="GSM9"):
        c2.anndata("GSM9", skip_failed=True)


@pytest.mark.parametrize("studies", [["GSE1"], ["GSE1", "GSE2"]])
def test_pool_counts_reports_units_skipped_inside_a_study(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, studies: list[str]
) -> None:
    pytest.importorskip("anndata")
    pytest.importorskip("scipy")
    made: dict[str, SeqoutCounts] = {}
    for k, acc in enumerate(("GSE1", "GSE2")):
        files: list[SuppFile] = []
        for i in (1, 2, 3):
            gsm = f"GSM{k}{i}"
            files += _supp(
                gsm,
                _write_triplet(tmp_path, gsm, ["TP53", "ACTB"], [_mk_bc(10 * k + i)]),
            )
        made[acc] = _local_counts(acc, files, tmp_path / acc)
    _truncate(tmp_path / "GSM02_matrix.mtx.gz")
    monkeypatch.setattr("seqout.counts.SeqoutCounts", lambda a, **_k: made[a])
    rep = pool_counts(studies, skip_failed=True).uns["seqout_combine_report"]
    n = 3 * len(studies)
    assert rep["n_units_requested"] == n
    assert rep["n_units_combined"] == n - 1
    assert rep["n_units_failed"] == 1
    assert rep["units"]["failed"]["sample"].tolist() == ["GSM02"]
    assert any(f"Partial cohort: combined {n - 1}/{n}" in w for w in rep["warnings"])


def test_blank_gene_names_reach_the_report() -> None:
    pytest.importorskip("anndata")
    ids = [f"ENSG{i:011d}" for i in range(4)]
    parts = {}
    for k in ("GSM1", "GSM2"):
        cm = _make_cm(ids, [_mk_bc(1), _mk_bc(2)], accession=k)
        cm.var["gene_name"] = ""
        parts[k] = cm
    out = bind_counts(parts)
    _use_gene_names(out)
    rep = out.uns["seqout_combine_report"]
    assert rep["features"]["gene_name_resolution_failed"] == ["GSM1", "GSM2"]
    assert sum("Gene-name resolution" in w for w in rep["warnings"]) == 1
