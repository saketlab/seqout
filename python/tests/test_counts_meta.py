"""Deposited per-cell annotation: classification, grouping and the join onto obs."""

import csv
import gzip
import io
import json
import logging
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from seqout import counts_meta
from seqout.counts import SeqoutCounts
from seqout.counts_model import SuppFile, Unit, group, match_gsm
from seqout.counts_names import (
    Role,
    classify,
    file_role,
    is_loose_annotation,
    is_normalised,
)
from seqout.exception import SeqoutError

# shared with the R tests. The sdist ships without the R tree, so these skip there
FIXTURES = Path(__file__).parents[2] / "R" / "tests" / "testthat" / "fixtures"
needs_fixtures = pytest.mark.skipif(
    not FIXTURES.exists(), reason="shared R fixtures are not in this checkout"
)
FTP = "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1/suppl"


def _role_rows():
    path = FIXTURES / "file-roles.tsv"
    if not path.exists():
        return []
    with path.open() as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _sidecar_cases():
    path = FIXTURES / "sidecar-cases.json"
    return json.loads(path.read_text()) if path.exists() else []


def _text(value):
    """One spelling for a value in either client: 13.0 and 13 are both "13"."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    if isinstance(value, (float, np.floating)) and float(value).is_integer():
        return str(int(value))
    return str(value)


def _write(path: Path, text: str, *, gz: bool = False) -> Path:
    data = text.encode()
    path.write_bytes(gzip.compress(data) if gz else data)
    return path


def _join(obs, frame, sample=None):
    key, rows = counts_meta.locate(obs, frame, sample)
    return obs if key is None else counts_meta.attach(obs, frame, key, rows)


def _supp(name, sample=None):
    return SuppFile(f"{FTP}/{name}", classify(name), sample)


def _local(path: Path, sample=None):
    return SuppFile(path.as_uri(), classify(path.name), sample)


def _handle(tmp_path, **kwargs):
    kwargs.setdefault("sample_metadata", False)
    return SeqoutCounts("GSE1", cache_dir=tmp_path / "cache", progress=False, **kwargs)


def _triplet(tmp_path, barcodes, stem="GSM1", sample="GSM1"):
    """A 10x triplet on disk with one count per cell."""
    # the triplet reader needs scipy, which a base install does not have
    pytest.importorskip("scipy")
    n = len(barcodes)
    lines = ["%%MatrixMarket matrix coordinate integer general", f"2 {n} {n}"]
    lines += [f"{1 + i % 2} {i + 1} {i + 1}" for i in range(n)]
    files = [
        _write(tmp_path / f"{stem}_matrix.mtx", "\n".join(lines) + "\n"),
        _write(tmp_path / f"{stem}_barcodes.tsv", "\n".join(barcodes) + "\n"),
        _write(tmp_path / f"{stem}_features.tsv", "G1\tG1\nG2\tG2\n"),
    ]
    return [_local(p, sample) for p in files]


@needs_fixtures
@pytest.mark.parametrize("row", _role_rows(), ids=lambda r: r["name"])
def test_file_role_agrees_with_the_r_client(row):
    assert file_role(row["name"]) == row["role"]
    assert is_loose_annotation(row["name"]) == (row["loose"] == "1")


@needs_fixtures
def test_role_fixture_covers_every_benchmark_layout():
    names = {r["name"] for r in _role_rows()}
    assert len(names) > 100
    for gse in ("GSE164378", "GSE158055", "GSE149614", "GSE131907", "GSE156625"):
        assert any(n.startswith(gse) for n in names), gse
    for gse in ("GSE178341", "GSE125449", "GSE151530", "GSE176078"):
        assert any(n.startswith(gse) for n in names), gse


@pytest.mark.parametrize(
    "name",
    [
        "GSE178341_crc10x_full_c295v4_submit_cluster.csv.gz",
        "GSE125449_Set1_samples.txt.gz",
        "GSE151530_Info.txt.gz",
        "GSE1_cell_info.tsv",
        "GSE1_clusters.csv",
        "GSE1.cells.txt.gz",
        "GSE1-coldata.csv",
    ],
)
def test_generic_annotation_words_stay_tables_by_name_alone(name):
    # a bulk study ships "all_samples.txt" as its counts. The name cannot tell
    assert file_role(name) == "table"
    assert is_loose_annotation(name)


@pytest.mark.parametrize(
    "name",
    [
        "GSE1_sample_counts.txt",
        "GSE1_cluster_expression.csv",
        "GSE1_cells_umi.tsv.gz",
        "GSE1_cluster_markers.csv",
        "GSE1_information_sheet.txt",
        "GSE1_samples.xlsx",
        "GSE1_resample.txt",
        "GSE1_cluster.h5",
    ],
)
def test_loose_annotation_needs_the_word_last_and_no_counts_word(name):
    assert not is_loose_annotation(name)


def test_metatables_is_annotation_by_name():
    name = "GSE178341_crc10x_full_c295v4_submit_metatables.csv.gz"
    assert file_role(name) == "metadata"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("GSE131907_Lung_Cancer_normalized_log2TPM_matrix.rds.gz", True),
        ("GSE131907_Lung_Cancer_raw_UMI_matrix.rds.gz", False),
        ("GSE149614_HCC.scRNAseq.S71915.normalized.txt.gz", True),
        ("GSE149614_HCC.scRNAseq.S71915.count.txt.gz", False),
        ("GSE1_scaled_data.csv", True),
        ("GSE1_raw_normalized.csv", False),
        ("GSE1_abnormal_tissue.csv", False),
    ],
)
def test_is_normalised(name, expected):
    assert is_normalised(name) is expected


def _units(names, **kwargs):
    return group([_supp(n, **kwargs) for n in names], "GSE1")


def test_loose_annotation_attaches_beside_a_10x_h5():
    # GSE178341
    units = _units(
        [
            "GSE178341_crc10x_full_c295v4_submit.h5",
            "GSE178341_crc10x_full_c295v4_submit_cluster.csv.gz",
            "GSE178341_crc10x_full_c295v4_submit_metatables.csv.gz",
        ]
    )
    preferred = [u for u in units if u.preferred]
    assert [u.fmt for u in preferred] == ["10x_h5"]
    assert preferred[0].has_metadata
    assert len(preferred[0].metadata_files) == 2
    # the name alone cannot rule out counts, so the table stays selectable
    assert [u.fmt for u in units if not u.preferred] == ["table"]


def test_loose_annotation_attaches_to_each_series_level_triplet():
    # GSE125449
    names = [
        f"GSE125449_Set{i}_{part}"
        for i in (1, 2)
        for part in (
            "matrix.mtx.gz",
            "barcodes.tsv.gz",
            "genes.tsv.gz",
            "samples.txt.gz",
        )
    ]
    units = [u for u in _units(names) if u.fmt == "10x_mtx"]
    assert [u.label for u in units] == ["gse125449_set1", "gse125449_set2"]
    for u in units:
        assert [f.name for f in u.metadata_files] == [
            "GSE125449_Set1_samples.txt.gz",
            "GSE125449_Set2_samples.txt.gz",
        ]


def test_info_table_attaches_beside_a_triplet():
    # GSE151530
    units = _units(
        [
            "GSE151530_matrix.mtx.gz",
            "GSE151530_barcodes.tsv.gz",
            "GSE151530_genes.tsv.gz",
            "GSE151530_Info.txt.gz",
        ]
    )
    preferred = [u for u in units if u.preferred]
    assert [u.fmt for u in preferred] == ["10x_mtx"]
    # a lone series-level triplet is the series, and R labels it the same way
    assert preferred[0].label == "GSE1"
    assert [f.name for f in preferred[0].metadata_files] == ["GSE151530_Info.txt.gz"]


@pytest.mark.parametrize(
    "names",
    [
        ["GSE1_all_samples.txt.gz"],
        ["GSE1_all_samples.txt.gz", "GSE1_raw_counts.txt.gz"],
        ["GSE1_samples.txt", "GSE1_seurat.rds"],
        ["GSE1_info.csv", "GSE1_RAW.tar"],
    ],
)
def test_without_a_single_cell_matrix_a_loose_name_stays_a_readable_table(names):
    units = _units(names)
    assert names[0] in [f.name for u in units for f in u.files]
    assert all(names[0] not in [f.name for f in u.metadata_files] for u in units)


def test_a_loose_table_never_costs_a_series_a_unit():
    # a single-cell sample, a sample that is a dense table, and a bulk table
    files = [
        _supp(f"GSM1_{part}", "GSM1")
        for part in ("matrix.mtx.gz", "barcodes.tsv.gz", "features.tsv.gz")
    ]
    files += [_supp("GSM2_T_cells.txt.gz", "GSM2"), _supp("GSE1_bulk_samples.txt.gz")]
    units = group(files, "GSE1")
    assert sorted(u.files[0].name for u in units if u.fmt == "table") == [
        "GSE1_bulk_samples.txt.gz",
        "GSM2_T_cells.txt.gz",
    ]
    by_sample = {u.sample: u for u in units}
    assert by_sample["GSM2"].preferred
    own = by_sample["GSM2"].files[0]
    assert own not in by_sample["GSM2"].metadata_files, (
        "a table does not annotate itself"
    )
    assert by_sample["GSM1"].fmt == "10x_mtx"


def test_a_counts_word_keeps_a_table_a_unit_beside_a_matrix():
    units = _units(
        [
            "GSM1_matrix.mtx.gz",
            "GSM1_barcodes.tsv.gz",
            "GSM1_features.tsv.gz",
            "GSE176078_Wu_etal_2021_bulkRNAseq_raw_counts.txt.gz",
        ]
    )
    assert sorted(u.fmt for u in units) == ["10x_mtx", "table"]
    assert not any(u.has_metadata for u in units)


@pytest.mark.parametrize(
    "names",
    [
        # GSE222791, GSE166635, GSE249843: triplets and nothing else
        [
            "GSM6932346_Can_matrix.mtx.gz",
            "GSM6932346_Can_barcodes.tsv.gz",
            "GSM6932346_Can_features.tsv.gz",
        ],
        [
            "GSM5076749_HCC1.matrix.mtx.gz",
            "GSM5076749_HCC1.barcodes.tsv.gz",
            "GSM5076749_HCC1.features.tsv.gz",
        ],
        [
            "GSM7996327_sc24-matrix.mtx.gz",
            "GSM7996327_sc24-barcodes.tsv.gz",
            "GSM7996327_sc24-features.tsv.gz",
        ],
        # GSE208308: one tar per sample
        ["GSM6340558_YX296_processed_data.tar.gz"],
    ],
)
def test_layouts_without_annotation_report_none(names):
    gsm = names[0].split("_")[0]
    units = group([_supp(n, gsm) for n in names], "GSE1")
    assert len(units) == 1
    assert not units[0].has_metadata
    assert units[0].metadata_files == []


def test_per_sample_annotation_reaches_only_its_own_sample():
    # GSE164378: series tables reach every unit, a GSM's clonotypes only that GSM
    files = [
        _supp(f"GSM{g}_RNA-{part}", f"GSM{g}")
        for g in (1, 2)
        for part in ("matrix.mtx.gz", "barcodes.tsv.gz", "features.tsv.gz")
    ]
    files += [
        _supp("GSE1_sc.meta.data_3P.csv.gz"),
        _supp("GSM2_TCRab_annotations.csv.gz", "GSM2"),
    ]
    by_sample = {
        u.sample: [f.name for f in u.metadata_files] for u in group(files, "GSE1")
    }
    assert by_sample == {
        "GSM1": ["GSE1_sc.meta.data_3P.csv.gz"],
        "GSM2": ["GSM2_TCRab_annotations.csv.gz", "GSE1_sc.meta.data_3P.csv.gz"],
    }


def test_raw_counts_are_preferred_over_a_normalised_copy():
    # GSE131907 and GSE149614 ship both. Alphabetical order picks normalised
    for names in (
        [
            "GSE131907_Lung_Cancer_normalized_log2TPM_matrix.rds.gz",
            "GSE131907_Lung_Cancer_raw_UMI_matrix.rds.gz",
        ],
        [
            "GSE149614_HCC.scRNAseq.S71915.normalized.txt.gz",
            "GSE149614_HCC.scRNAseq.S71915.count.txt.gz",
        ],
    ):
        preferred = [u for u in _units(names) if u.preferred]
        assert [u.files[0].name for u in preferred] == [names[1]]


def test_raw_triplet_stays_preferred_over_an_annotated_h5ad():
    # GSE156625: the h5ad carries obs, but its X is whatever the authors left there
    units = _units(
        [
            "GSE156625_HCCmatrix.mtx.gz",
            "GSE156625_HCCbarcodes.tsv.gz",
            "GSE156625_HCCgenes.tsv.gz",
            "GSE156625_HCCscanpyobj.h5ad.gz",
            "GSE156625_HCCF_integrated.RData.gz",
        ]
    )
    by_fmt = {u.fmt: u for u in units}
    assert by_fmt["10x_mtx"].preferred
    assert not by_fmt["10x_mtx"].has_metadata
    assert not by_fmt["h5ad"].preferred
    assert by_fmt["h5ad"].has_metadata
    assert by_fmt["rds"].has_metadata


@needs_fixtures
@pytest.mark.parametrize("case", _sidecar_cases(), ids=lambda c: c["name"])
def test_sidecar_join_agrees_with_the_r_client(case, tmp_path):
    path = _write(tmp_path / case["file"], case["text"], gz=case["gz"])
    obs = pd.DataFrame(case["obs"], index=pd.Index(case["cells"], name="barcode"))
    out = _join(obs, counts_meta.read_sidecar(path), case["sample"])

    assert list(out.index) == case["cells"], (
        "a join never adds, drops or reorders cells"
    )
    added = [c for c in out.columns if c not in case["obs"]]
    assert added == list(case["expect"])
    for col, want in case["expect"].items():
        assert [_text(v) for v in out[col]] == want, col
    for col, want in case["obs"].items():
        assert list(out[col]) == want, f"{col} was overwritten"


@needs_fixtures
def test_sidecar_fixture_is_broad():
    assert len(_sidecar_cases()) >= 30


def test_chance_collisions_with_a_sibling_library_do_not_join():
    cells = pd.Index([f"BC{i:04d}-1" for i in range(1000)])
    obs = pd.DataFrame(index=cells)
    # 1000 rows for another library. 10 barcodes coincide, as about 1% do in 10x
    other = [f"BC{i:04d}-1" for i in range(10)] + [f"XX{i:04d}-1" for i in range(990)]
    frame = pd.DataFrame({"barcode": other, "celltype": "wrong"})
    assert counts_meta.locate(obs, frame)[0] is None
    assert _join(obs, frame).shape[1] == 0


def test_a_series_table_still_joins_a_small_unit():
    # 50 cells of one sample inside an annotation of 100,000 cells
    cells = [f"S1_BC{i:05d}" for i in range(50)]
    keys = cells + [f"S2_BC{i:05d}" for i in range(99_950)]
    frame = pd.DataFrame({"cell": keys, "celltype": "T"})
    out = _join(pd.DataFrame(index=pd.Index(cells)), frame)
    assert out["celltype"].notna().all()


def test_a_raw_matrix_keeps_the_annotation_of_its_called_cells():
    # raw output lists every barcode, but the authors annotated the 60 they kept
    cells = [f"BC{i:05d}-1" for i in range(5000)]
    frame = pd.DataFrame({"barcode": cells[:60], "celltype": "T"})
    out = _join(pd.DataFrame(index=pd.Index(cells)), frame)
    assert out["celltype"].notna().sum() == 60


def test_a_subsampled_unit_keeps_its_annotation():
    keys = [f"BC{i:05d}-1" for i in range(20_000)]
    frame = pd.DataFrame(
        {"barcode": keys, "celltype": [f"t{i % 7}" for i in range(20_000)]}
    )
    cells = keys[::100]
    out = _join(pd.DataFrame(index=pd.Index(cells)), frame)
    assert list(out["celltype"]) == [f"t{i % 7}" for i in range(0, 20_000, 100)]


def test_exact_matches_win_over_looser_spellings():
    # the exact spelling gets half of what the loosest gets, so it stands
    frame = pd.DataFrame({"barcode": ["AAAC-1", "AAAG"], "celltype": ["T", "B"]})
    out = _join(pd.DataFrame(index=pd.Index(["AAAC-1", "AAAG-1"])), frame)
    assert [_text(v) for v in out["celltype"]] == ["T", None]


def test_a_stricter_spelling_wins_unless_a_looser_one_doubles_it():
    cells = pd.Index([f"B{i:03d}-1" for i in range(100)])
    # the sample's own prefixed rows, and another sample's rows for the rest
    own = [f"GSM1_B{i:03d}-1" for i in range(60)]
    other = [f"GSM2_B{i:03d}-1" for i in range(60, 100)]
    rows = counts_meta.match_cells(cells, pd.Index(own + other), "GSM1")
    assert (rows >= 0).sum() == 60, "GSM2's rows are not this sample's cells"

    # 5 chance twins under the exact spelling, the real rows under -N stripped
    keys = [f"B{i:03d}-1" for i in range(5)] + [f"B{i:03d}-2" for i in range(5, 100)]
    rows = counts_meta.match_cells(cells, pd.Index(keys))
    assert (rows >= 0).sum() == 100


def test_match_cells_reports_rows_not_values():
    rows = counts_meta.match_cells(
        pd.Index(["b", "zz", "a"]), pd.Series(["a", "b", "c"])
    )
    assert rows.tolist() == [1, -1, 0]


def test_the_column_naming_most_cells_is_the_key():
    frame = pd.DataFrame(
        {
            "alias": ["AAAC-1", "x", "y"],
            "barcode": ["AAAC-1", "AAAG-1", "AAAT-1"],
            "celltype": ["T", "B", "Mono"],
        }
    )
    obs = pd.DataFrame(index=pd.Index(["AAAC-1", "AAAG-1", "AAAT-1"]))
    key, rows = counts_meta.locate(obs, frame)
    assert key == "barcode"
    assert rows.tolist() == [0, 1, 2]
    assert list(counts_meta.attach(obs, frame, key, rows).columns) == [
        "alias",
        "celltype",
    ]


def test_join_preserves_dtypes_and_the_index_name():
    frame = pd.DataFrame(
        {"barcode": ["a", "b"], "n": [1, 2], "f": [0.5, 1.5], "s": ["x", "y"]}
    )
    obs = pd.DataFrame(index=pd.Index(["a", "b"], name="barcode"))
    out = _join(obs, frame)
    assert out.index.name == "barcode"
    assert out["n"].tolist() == [1, 2]
    assert out["f"].tolist() == [0.5, 1.5]
    assert out["s"].tolist() == ["x", "y"]


def test_read_sidecar_keeps_floats_exact(tmp_path):
    path = _write(tmp_path / "m.csv", "barcode,x\na,0.1\nb,3.0000000000000004\n")
    assert counts_meta.read_sidecar(path)["x"].tolist() == [0.1, 3.0000000000000004]


def test_read_sidecar_survives_bytes_that_are_not_utf8(tmp_path):
    path = tmp_path / "m.csv"
    path.write_bytes(b"barcode,donor\na,Jos\xe9\nb,Ana\n")
    frame = counts_meta.read_sidecar(path)
    assert frame["barcode"].tolist() == ["a", "b"]


def test_a_triplet_reads_with_its_sidecar_joined(tmp_path):
    files = _triplet(tmp_path, ["AAAC-1", "AAAG-1", "AAAT-1"])
    meta = _write(
        tmp_path / "GSE1_cell_metadata.csv.gz",
        "barcode,celltype,lineage\n"
        "GSM1_AAAC-1,Hepatocyte,Epi\nGSM1_AAAT-1,CD8 T,Immune\n",
        gz=True,
    )
    unit = Unit("GSM1", "10x_mtx", files, sample="GSM1", metadata_files=[_local(meta)])
    m = _handle(tmp_path)._read(unit)

    assert m.shape == (3, 2)
    assert [_text(v) for v in m.obs["celltype"]] == ["Hepatocyte", None, "CD8 T"]
    assert "celltype" in m.metadata_fields["celltype"]
    adata = m.to_anndata()
    assert [_text(v) for v in adata.obs["lineage"]] == ["Epi", None, "Immune"]


def test_a_table_matrix_reads_with_its_sidecar_joined(tmp_path):
    # GSE149614: genes by cells as text, annotation beside it
    cells = [f"HCC01T_BC{i:03d}" for i in range(450)]
    table = _write(
        tmp_path / "GSE1_HCC.count.txt",
        "\t".join(cells)
        + "\n"
        + "\n".join(
            f"G{g}\t" + "\t".join(str((g + i) % 3) for i in range(450))
            for g in range(4)
        )
        + "\n",
    )
    meta = _write(
        tmp_path / "GSE1_HCC.metadata.updated.txt",
        "Cell\tsample\tcelltype\n"
        + "".join(
            f"{c}\tHCC01T\t{'T/NK' if i % 2 else 'Myeloid'}\n"
            for i, c in enumerate(cells)
        ),
    )
    unit = Unit("x", "table", [_local(table)], metadata_files=[_local(meta)])
    m = _handle(tmp_path)._read(unit)
    assert m.shape == (450, 4)
    assert m.obs["celltype"].tolist()[:2] == ["Myeloid", "T/NK"]
    assert m.obs["sample"].eq("HCC01T").all()


def test_each_library_takes_its_own_table_whatever_order_they_come_in(tmp_path):
    # GSE125449: Set1 and Set2 share the columns and, by chance, a few barcodes
    set1 = [f"BC{i:04d}-1" for i in range(200)]
    set2 = [f"BC{i:04d}-1" for i in range(190, 400)]
    tables = {}
    for name, cells, label in (("Set1", set1, "one"), ("Set2", set2, "two")):
        tables[name] = _local(
            _write(
                tmp_path / f"GSE1_{name}_samples.txt",
                "Sample\tCell Barcode\tType\n"
                + "".join(f"S\t{c}\t{label}\n" for c in cells),
            )
        )
    for order in (["Set1", "Set2"], ["Set2", "Set1"]):
        for stem, cells, label in (("Set1", set1, "one"), ("Set2", set2, "two")):
            files = _triplet(tmp_path, cells, stem=f"GSE1_{stem}", sample=None)
            unit = Unit(
                stem, "10x_mtx", files, metadata_files=[tables[n] for n in order]
            )
            m = _handle(tmp_path)._read(unit)
            assert m.obs["Type"].eq(label).all(), (order, stem)


def test_a_sidecar_for_other_cells_adds_no_empty_columns(tmp_path, caplog):
    files = _triplet(tmp_path, ["AAAC-1", "AAAG-1"])
    tcr = _write(
        tmp_path / "GSM1_TCRab_annotations.csv",
        "barcode,cdr3\nGGGA-1,CAVR\nGGGC-1,CASS\n",
    )
    unit = Unit(
        "GSM1", "10x_mtx", files, sample="GSM1", metadata_files=[_local(tcr, "GSM1")]
    )
    with caplog.at_level(logging.INFO, logger="seqout.counts"):
        m = _handle(tmp_path)._read(unit)
    assert list(m.obs.columns) == []
    assert "does not name this unit's cells" in caplog.text


@pytest.mark.parametrize(
    "content",
    [b"", b"\x00\x01\x02\xff\xfe", b"barcode\n", b'barcode,"unterminated\nAAAC-1,x\n'],
    ids=["empty", "binary", "one-column", "broken-quote"],
)
def test_an_unusable_sidecar_never_breaks_the_read(tmp_path, content):
    files = _triplet(tmp_path, ["AAAC-1", "AAAG-1"])
    bad = tmp_path / "GSE1_cell_metadata.csv"
    bad.write_bytes(content)
    unit = Unit("GSM1", "10x_mtx", files, sample="GSM1", metadata_files=[_local(bad)])
    m = _handle(tmp_path)._read(unit)
    assert m.shape == (2, 2)
    assert list(m.obs.columns) == []


def test_a_parsed_sidecar_is_read_once_for_all_units(tmp_path, monkeypatch):
    meta = _local(
        _write(tmp_path / "GSE1_cell_metadata.csv", "barcode,t\nA1,x\nB1,y\n")
    )
    counts = _handle(tmp_path)
    calls = []
    real = counts_meta.read_sidecar
    monkeypatch.setattr(
        counts_meta, "read_sidecar", lambda p: calls.append(p) or real(p)
    )
    for stem, cells in (("GSM1", ["A1"]), ("GSM2", ["B1"])):
        unit = Unit(
            stem,
            "10x_mtx",
            _triplet(tmp_path, cells, stem, stem),
            sample=stem,
            metadata_files=[meta],
        )
        assert counts._read(unit).obs["t"].notna().all()
    assert len(calls) == 1


def test_gunzip_beside_keeps_two_gzipped_r_files_apart(tmp_path):
    # saveRDS() gzips without a .gz suffix: x.rds and x.rda must not share "x"
    from seqout.counts_io import _gunzip_beside

    rds = tmp_path / "x.rds"
    rda = tmp_path / "x.rda"
    rds.write_bytes(gzip.compress(b"from rds"))
    rda.write_bytes(gzip.compress(b"from rda"))
    assert _gunzip_beside(rds).read_bytes() == b"from rds"
    assert _gunzip_beside(rda).read_bytes() == b"from rda"
    named = tmp_path / "y.h5ad.gz"
    named.write_bytes(gzip.compress(b"h5"))
    assert _gunzip_beside(named) == tmp_path / "y.h5ad"
    plain = tmp_path / "z.h5ad"
    plain.write_bytes(b"h5")
    assert _gunzip_beside(plain) == plain


def test_gunzip_beside_leaves_nothing_behind_when_the_stream_is_cut(tmp_path):
    from seqout.counts_io import _gunzip_beside

    cut = tmp_path / "cut.h5ad.gz"
    cut.write_bytes(gzip.compress(bytes(range(256)) * 4096)[:2000])
    with pytest.raises(EOFError):
        _gunzip_beside(cut)
    assert not (tmp_path / "cut.h5ad").exists(), "a partial copy would be reused"


def _tar(path: Path, members: dict[str, str]) -> Path:
    with tarfile.open(path, "w:gz") as tf:
        for name, text in members.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


_MTX = "%%MatrixMarket matrix coordinate integer general\n2 3 3\n1 1 5\n2 2 7\n1 3 1\n"
_WU = {
    # GSE176078: one directory per sample, annotation inside
    "CID1/count_matrix_sparse.mtx": _MTX,
    "CID1/count_matrix_barcodes.tsv": "CID1_AAAC\nCID1_AAAG\nCID1_AAAT\n",
    "CID1/count_matrix_genes.tsv": "G1\nG2\n",
    "CID1/metadata.csv": (
        ",orig.ident,celltype_major\nCID1_AAAC,CID1,T-cells\n"
        "CID1_AAAG,CID1,B-cells\nCID1_AAAT,CID1,Myeloid\n"
    ),
}


def _tar_unit(cache: Path, members, metadata_files=()):
    pytest.importorskip("scipy")
    cache.mkdir(parents=True, exist_ok=True)
    _tar(cache / "GSM1_CID1.tar.gz", members)
    return Unit(
        "GSM1",
        "tar",
        [SuppFile(f"{FTP}/GSM1_CID1.tar.gz", Role.Tar, "GSM1")],
        sample="GSM1",
        platform="GPL1",
        metadata_files=list(metadata_files),
    )


def test_a_tar_reads_with_the_annotation_packed_inside_it(tmp_path):
    counts = _handle(tmp_path)
    m = counts._read(_tar_unit(tmp_path / "cache", _WU))
    assert m.shape == (3, 2)
    assert m.fmt == "10x_mtx"
    assert m.obs["celltype_major"].tolist() == ["T-cells", "B-cells", "Myeloid"]
    assert m.obs["orig.ident"].eq("CID1").all()


def test_a_tar_unit_keeps_its_gsm_and_platform(tmp_path):
    counts = _handle(tmp_path)
    inner = counts._expand_tar(_tar_unit(tmp_path / "cache", _WU))
    assert (inner.sample, inner.platform) == ("GSM1", "GPL1")
    assert counts._read(inner).accession == "GSM1"


_TENX = {
    "cart1 filtered_feature_bc_matrix/matrix.mtx": _MTX,
    "cart1 filtered_feature_bc_matrix/barcodes.tsv": "AAAC\nAAAG\nAAAT\n",
    "cart1 filtered_feature_bc_matrix/features.tsv": "G1\tG1\nG2\tG2\n",
}


def _zip(path: Path, members: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return path


def _raw_tar_unit() -> Unit:
    return Unit("GSE1_RAW.tar", "tar", [SuppFile(f"{FTP}/GSE1_RAW.tar", Role.Tar)])


def test_a_zip_reads_as_a_tar_does(tmp_path):
    # GSE187438: one zip of a CellRanger directory for each GSM
    pytest.importorskip("scipy")
    cache = tmp_path / "cache"
    cache.mkdir()
    name = "GSM1_cart1_filtered_feature_bc_matrix.zip"
    _zip(cache / name, _TENX)
    assert classify(name) is Role.Tar
    unit = Unit(
        "GSM1", "tar", [SuppFile(f"{FTP}/{name}", Role.Tar, "GSM1")], sample="GSM1"
    )
    assert _handle(tmp_path)._read(unit).shape == (3, 2)


def test_a_zip_inside_a_tar_gives_its_gsm_to_the_unit(tmp_path):
    pytest.importorskip("scipy")
    cache = tmp_path / "cache"
    cache.mkdir()
    inner = _zip(tmp_path / "GSM7_cart1_filtered_feature_bc_matrix.zip", _TENX)
    with tarfile.open(cache / "GSE1_RAW.tar", "w") as tf:
        tf.add(inner, arcname=inner.name)
    unit = _raw_tar_unit()
    counts = _handle(tmp_path)
    assert counts._expand_tar(unit).sample == "GSM7"
    assert counts._read(unit).shape == (3, 2)


def test_a_tar_with_no_matrix_leaves_no_cache_directory(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    _tar(cache / "GSE1_RAW.tar", {"GSM1_report.pdf": "x"})
    unit = _raw_tar_unit()
    with pytest.raises(ValueError, match="no readable matrix"):
        _handle(tmp_path)._expand_tar(unit)
    assert not list(cache.glob("*.extracted"))


def test_a_broken_tar_leaves_no_scratch_directory(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "GSE1_RAW.tar").write_bytes(b"not a tar")
    with pytest.raises(SeqoutError, match="could not read tar archive") as exc:
        _handle(tmp_path)._expand_tar(_raw_tar_unit())
    assert isinstance(exc.value.__cause__, tarfile.ReadError)
    assert [p.name for p in cache.iterdir()] == ["GSE1_RAW.tar"]


def test_reading_one_unit_of_a_study_with_none_says_so(tmp_path, monkeypatch):
    counts = _handle(tmp_path)
    monkeypatch.setattr(counts, "units", lambda **_kw: [])
    with pytest.raises(KeyError, match="no readable units in GSE1"):
        counts._one(None)


def test_a_matrix_takes_the_name_files_of_its_lengths(tmp_path):
    # GSE207192: four matrices, a gene file for each, one cell file for each pair
    pytest.importorskip("scipy")
    cache = tmp_path / "cache"
    cache.mkdir()
    texts = {
        "GSE1_Post_scRNA_Raw_Counts.mtx": _MTX,
        "GSE1_Post_ADT_Raw_Counts.mtx": _MTX.splitlines()[0]
        + "\n1 3 2\n1 1 5\n1 3 1\n",
        "GSE1_Post_scRNA_Raw_Counts_features_rownames.csv": "RNAfeatures\nG1\nG2\n",
        "GSE1_Post_scADT_Raw_Counts_features_rownames.csv": "ADTfeatures\nCD3E\n",
        "GSE1_Post_scADT_and_scRNA_Raw_Counts_cells_colnames.csv": "Cells\nA\nB\nC\n",
    }
    for name, text in texts.items():
        (cache / name).write_text(text)
    units = _units(list(texts))
    assert [u.label for u in units if u.preferred] == ["GSE1_Post_scRNA_Raw_Counts.mtx"]
    counts = _handle(tmp_path)
    assert [counts._read(u).shape for u in units] == [(3, 1), (3, 2)]


def test_series_level_files_of_one_rank_are_all_preferred():
    # GSE168940: one CellRanger .h5 for each patient, and no file on a GSM
    units = _units(
        [
            "GSE1_pt1-filtered_feature_bc_matrix.h5",
            "GSE1_pt2-filtered_feature_bc_matrix.h5",
            "GSE1_seurat.rds.gz",
        ]
    )
    assert [u.fmt for u in units if u.preferred] == ["10x_h5", "10x_h5"]


def test_the_raw_tar_comes_after_another_series_level_file():
    # GSE125881: the samples have clonotype tables only
    units = _units(["GSE1_RAW.tar", "GSE1_raw.expMatrix.csv.gz"])
    assert [u.label for u in units if u.preferred] == ["GSE1_raw.expMatrix.csv.gz"]


def test_series_level_files_are_not_preferred_beside_per_sample_files():
    units = group(
        [
            _supp("GSM1_a.h5", sample="GSM1"),
            _supp("GSE1_x.h5"),
            _supp("GSE1_y.h5"),
        ],
        "GSE1",
    )
    assert [u.sample for u in units if u.preferred] == ["GSM1"]


def test_a_tar_keeps_series_level_annotation_from_outside_it(tmp_path):
    members = {k: v for k, v in _WU.items() if not k.endswith("metadata.csv")}
    outside = _write(
        tmp_path / "GSE1_cell_annotation.csv",
        "cell,lineage\nCID1_AAAC,Immune\nCID1_AAAT,Immune\nCID9_AAAC,Epi\n",
    )
    counts = _handle(tmp_path)
    unit = _tar_unit(tmp_path / "cache", members, [_local(outside)])
    inner = counts._expand_tar(unit)
    assert [f.name for f in inner.metadata_files] == ["GSE1_cell_annotation.csv"]
    assert [_text(v) for v in counts._read(unit).obs["lineage"]] == [
        "Immune",
        None,
        "Immune",
    ]


def test_a_tar_merges_inner_and_outer_annotation_without_repeating_a_file(tmp_path):
    outside = _local(
        _write(
            tmp_path / "GSE1_cell_annotation.csv", "cell,lineage\nCID1_AAAC,Immune\n"
        )
    )
    counts = _handle(tmp_path)
    unit = _tar_unit(tmp_path / "cache", _WU, [outside])
    # the second expansion reuses the extracted directory
    for _ in range(2):
        names = [f.name for f in counts._expand_tar(unit).metadata_files]
        assert names == ["CID1/metadata.csv", "GSE1_cell_annotation.csv"]
    obs = counts._read(unit).obs
    assert {"celltype_major", "lineage"} <= set(obs.columns)


def test_a_tar_without_annotation_reads_clean(tmp_path):
    # GSE208308
    members = {
        "YX296/matrix.mtx": _MTX,
        "YX296/barcodes.tsv": "AAAC-1\nAAAG-1\nAAAT-1\n",
        "YX296/features.tsv": "G1\tG1\nG2\tG2\n",
    }
    m = _handle(tmp_path)._read(_tar_unit(tmp_path / "cache", members))
    assert m.shape == (3, 2)
    assert list(m.obs.columns) == []


def test_a_loosely_named_table_inside_a_tar_is_annotation(tmp_path):
    members = {
        "s/matrix.mtx": _MTX,
        "s/barcodes.tsv": "AAAC-1\nAAAG-1\nAAAT-1\n",
        "s/features.tsv": "G1\tG1\nG2\tG2\n",
        "s/cell_info.txt": "Cell\tType\nAAAC-1\tT\nAAAG-1\tB\nAAAT-1\tNK\n",
    }
    m = _handle(tmp_path)._read(_tar_unit(tmp_path / "cache", members))
    assert m.obs["Type"].tolist() == ["T", "B", "NK"]


def _with_design(counts, design: dict[str, dict], descriptions=None):
    frame = pd.DataFrame.from_dict(design, orient="index")
    frame.index.name = "sample"
    counts._design = frame
    counts._samples = [
        SimpleNamespace(accession=gsm, description=(descriptions or {}).get(gsm))
        for gsm in frame.index
    ]
    return counts


def test_an_unannotated_sample_gets_its_geo_characteristics(tmp_path):
    # GSE208308, GSE222791, GSE166635, GSE249843
    counts = _with_design(
        _handle(tmp_path, sample_metadata=True),
        {"GSM1": {"title": "scRNAseq-296", "tissue": "biopsy of HCC", "age": "61"}},
    )
    unit = Unit(
        "GSM1", "10x_mtx", _triplet(tmp_path, ["AAAC-1", "AAAG-1"]), sample="GSM1"
    )
    obs = counts._read(unit).obs
    assert obs["tissue"].eq("biopsy of HCC").all()
    assert obs["age"].eq("61").all()
    assert obs["title"].eq("scRNAseq-296").all()
    assert obs["sample"].eq("GSM1").all()


def test_per_cell_values_win_over_sample_level_ones(tmp_path):
    counts = _with_design(
        _handle(tmp_path, sample_metadata=True),
        {"GSM1": {"title": "t", "tissue": "liver"}},
    )
    meta = _local(
        _write(tmp_path / "GSE1_cell_metadata.csv", "b,tissue\nAAAC-1,tumour core\n")
    )
    unit = Unit(
        "GSM1",
        "10x_mtx",
        _triplet(tmp_path, ["AAAC-1", "AAAG-1"]),
        sample="GSM1",
        metadata_files=[meta],
    )
    obs = counts._read(unit).obs
    assert [_text(v) for v in obs["tissue"]] == ["tumour core", None]
    assert obs["title"].eq("t").all()


def test_a_pooled_matrix_maps_cells_to_gsms_through_the_deposited_sample_column(
    tmp_path,
):
    # GSE125449, GSE151530: the per-cell sample id is a GSM's title
    counts = _with_design(
        _handle(tmp_path, sample_metadata=True),
        {
            "GSM10": {"title": "S02_P01_LCP21", "cancer type": "HCC"},
            "GSM11": {"title": "S07_P02_LCP28", "cancer type": "iCCA"},
            "GSM12": {"title": "S99_unused", "cancer type": "HCC"},
        },
    )
    cells = ["AAAC-1", "AAAG-1", "AAAT-1", "AACA-1"]
    meta = _local(
        _write(
            tmp_path / "GSE1_samples.txt",
            "Sample\tCell Barcode\tType\n"
            "S02_P01_LCP21\tAAAC-1\tCAF\nS07_P02_LCP28\tAAAG-1\tTEC\n"
            "S02_P01_LCP21\tAAAT-1\tCAF\n",
        )
    )
    unit = Unit(
        "GSE1",
        "10x_mtx",
        _triplet(tmp_path, cells, "GSE1", None),
        metadata_files=[meta],
    )
    obs = counts._read(unit).obs
    assert list(obs.index) == cells
    assert [_text(v) for v in obs["sample"]] == ["GSM10", "GSM11", "GSM10", None]
    assert [_text(v) for v in obs["cancer type"]] == ["HCC", "iCCA", "HCC", None]
    assert [_text(v) for v in obs["Type"]] == ["CAF", "TEC", "CAF", None]


def test_the_authors_own_sample_column_survives_the_gsm_mapping(tmp_path):
    # GSE149614 names its per-cell column "sample"
    counts = _with_design(
        _handle(tmp_path, sample_metadata=True),
        {
            "GSM10": {"title": "HCC01T", "stage": "I"},
            "GSM11": {"title": "HCC02T", "stage": "II"},
        },
    )
    meta = _local(
        _write(
            tmp_path / "GSE1_metadata.txt",
            "Cell\tsample\nc1\tHCC01T\nc2\tHCC02T\nc3\tHCC01T\n",
        )
    )
    unit = Unit(
        "GSE1",
        "10x_mtx",
        _triplet(tmp_path, ["c1", "c2", "c3"], "GSE1", None),
        metadata_files=[meta],
    )
    obs = counts._read(unit).obs
    assert obs["sample"].tolist() == ["GSM10", "GSM11", "GSM10"]
    assert obs["sample_orig"].tolist() == ["HCC01T", "HCC02T", "HCC01T"]
    assert obs["stage"].tolist() == ["I", "II", "I"]


def test_a_sample_id_in_the_title_brackets_maps_cells_to_gsms(tmp_path):
    # GSE178341: "... from patient C103_T [C103_T_1_1_0_c1_v2]", batchID per cell
    counts = _with_design(
        _handle(tmp_path, sample_metadata=True),
        {
            "GSM10": {
                "title": "CRC from patient C103_T [C103_T_1_1_0_c1_v2]",
                "site": "left",
            },
            "GSM11": {
                "title": "CRC from patient C103_T [C103_T_1_1_3_c1_v2] ",
                "site": "right",
            },
        },
    )
    meta = _local(
        _write(
            tmp_path / "GSE1_cluster.csv",
            "sampleID,batchID\nc1,C103_T_1_1_0_c1_v2\nc2,C103_T_1_1_3_c1_v2\n"
            "c3,C103_T_1_1_0_c1_v2\n",
        )
    )
    unit = Unit(
        "GSE1",
        "10x_mtx",
        _triplet(tmp_path, ["c1", "c2", "c3"], "GSE1", None),
        metadata_files=[meta],
    )
    obs = counts._read(unit).obs
    assert obs["sample"].tolist() == ["GSM10", "GSM11", "GSM10"]
    assert obs["site"].tolist() == ["left", "right", "left"]


@pytest.mark.parametrize(
    ("titles", "values", "expected"),
    [
        # the whole title wins before its bracketed tail is tried
        (["a [x]", "b [y]"], ["a [x]", "b [y]"], ["GSM1", "GSM2"]),
        (["a [x]", "b [y]"], ["y", "x"], ["GSM2", "GSM1"]),
        # one technology tag for every sample names none of them
        (["a [scRNA-seq]", "b [scRNA-seq]"], ["scRNA-seq"], None),
        # brackets in the middle of a title are prose, not an id
        (["a [x] rep1", "b [y] rep2"], ["x", "y"], None),
        (["a", "b"], ["x"], None),
        (["a [X1]", "b [x2]"], ["x1", "X2"], ["GSM1", "GSM2"]),
        ([None, "b [y]"], ["y"], ["GSM2"]),
    ],
)
def test_match_gsm_reads_a_bracketed_title_tail(titles, values, expected):
    fields = pd.DataFrame(
        {"title": titles}, index=[f"GSM{i + 1}" for i in range(len(titles))]
    )
    assert match_gsm(values, fields) == expected


def test_a_cell_type_column_is_not_mistaken_for_a_sample_column(tmp_path):
    # two GSMs share the title "T cells": the value names no single sample
    counts = _with_design(
        _handle(tmp_path, sample_metadata=True),
        {
            "GSM10": {"title": "T cells"},
            "GSM11": {"title": "T cells"},
            "GSM12": {"title": "x"},
        },
    )
    meta = _local(
        _write(
            tmp_path / "GSE1_metadata.txt",
            "Cell\ttype\nc1\tT cells\nc2\tT cells\nc3\tB\n",
        )
    )
    unit = Unit(
        "GSE1",
        "10x_mtx",
        _triplet(tmp_path, ["c1", "c2", "c3"], "GSE1", None),
        metadata_files=[meta],
    )
    obs = counts._read(unit).obs
    assert "sample" not in obs.columns
    assert obs["type"].tolist() == ["T cells", "T cells", "B"]


def test_a_sample_title_is_tried_on_every_column_before_any_characteristic(tmp_path):
    # sorted populations: "T cell" is a GSM's characteristic and a predicted label
    counts = _with_design(
        _handle(tmp_path, sample_metadata=True),
        {
            "GSM10": {"title": "donorA", "cell type": "T cell"},
            "GSM11": {"title": "donorB", "cell type": "B cell"},
        },
    )
    meta = _local(
        _write(
            tmp_path / "GSE1_metadata.txt",
            "Cell\tpredicted\torig.ident\n"
            "c1\tT cell\tdonorB\nc2\tB cell\tdonorB\nc3\tT cell\tdonorA\n",
        )
    )
    unit = Unit(
        "GSE1",
        "10x_mtx",
        _triplet(tmp_path, ["c1", "c2", "c3"], "GSE1", None),
        metadata_files=[meta],
    )
    obs = counts._read(unit).obs
    assert obs["sample"].tolist() == ["GSM11", "GSM11", "GSM10"]


def test_an_object_holds_annotation_only_under_a_conventional_name():
    from seqout.counts_rds import _OBS_META_TOKENS, _find_metadata

    meta = pd.DataFrame({"celltype": ["T", "B"]}, index=["c1", "c2"])
    stray = pd.DataFrame({"pc": [0.1, 0.2, 0.3]})
    seurat = SimpleNamespace(**{"meta.data": meta, "reductions": {"pca": stray}})
    assert _find_metadata(seurat, None, _OBS_META_TOKENS) is meta
    # the matrix says how long the table is. Without it a stray frame is not it
    assert _find_metadata(SimpleNamespace(misc=stray), None, _OBS_META_TOKENS) is None
    assert _find_metadata(SimpleNamespace(misc=stray), 3, _OBS_META_TOKENS) is stray
    # a matrix of no cells has no table, whatever the object carries
    assert _find_metadata(SimpleNamespace(misc=stray), 0, _OBS_META_TOKENS) is None
    assert _find_metadata(seurat, 0, _OBS_META_TOKENS) is None


@pytest.mark.network  # system R required, excluded from plain CI
def test_a_seurat_object_deposited_as_annotation_joins(tmp_path):
    import shutil
    import subprocess

    rscript = shutil.which("Rscript")
    if rscript is None:
        pytest.skip("no Rscript")
    out = tmp_path / "GSE1_cell_metadata.rds"
    code = (
        'if (!requireNamespace("SeuratObject", quietly = TRUE)) quit(status = 42);'
        "m <- Matrix::Matrix(matrix(1:6, 2, 3, dimnames = list(c('G1','G2'),"
        " c('AAAC-1','AAAG-1','AAAT-1'))), sparse = TRUE);"
        "so <- SeuratObject::CreateSeuratObject(counts = m);"
        "so$celltype <- c('T cell', 'B cell', 'NK');"
        f"saveRDS(so, '{out}')"
    )
    p = subprocess.run(  # noqa: S603, rscript path from shutil.which
        [rscript, "--vanilla", "-e", code], capture_output=True, text=True, check=False
    )
    if p.returncode == 42:
        pytest.skip("SeuratObject is not installed")
    assert p.returncode == 0, p.stderr
    frame = counts_meta.read_sidecar(out)
    obs = pd.DataFrame(index=["AAAG-1", "AAAC-1", "ZZZZ-1"])
    key, rows = counts_meta.locate(obs, frame)
    joined = counts_meta.attach(obs, frame, key, rows)
    assert [_text(v) for v in joined["celltype"]] == ["B cell", "T cell", None]


BC = ["AAACCTGAGATCGATA", "AAACCTGAGCAGGTCA", "AAACCTGCATGCTAGT"]


def test_a_table_with_no_barcodes_has_no_library_tag():
    keys = counts_meta.KeyForms(pd.Index(["k1", "k2"]))
    assert counts_meta._by_library_tag(pd.Index(["c1", "c2"]), keys) is None


def test_no_tag_is_chosen_when_none_names_these_cells():
    keys = counts_meta.KeyForms(pd.Index([f"A_{BC[0]}-1", f"B_{BC[0]}-1"]))
    assert counts_meta._by_library_tag(pd.Index([f"{BC[1]}-1"]), keys) is None


def test_cells_without_a_barcode_never_match_a_placeholder():
    cells = pd.Index(["cell_1", f"{BC[0]}-1"])
    keys = pd.Series(["row_1", f"HC1_{BC[0]}-1", f"HC1_{BC[1]}-1"])
    found = counts_meta.match_cells(cells, keys)
    assert found.tolist() == [-1, 1]


@pytest.mark.parametrize(
    ("key", "cell"),
    [
        ("HC1_{b}-1", "{b}-1"),
        ("g001_{b}", "{b}-1"),
        ("{b}-1_3", "{b}-1"),
        ("HTO3_{b}.1", "{b}-1"),
        ("{b}-1-1", "{b}.1.1"),
        ("lib2:{b}x", "{b}"),
        ("{b}", "GSM1_{b}-1"),
    ],
)
def test_every_wrapping_of_a_barcode_matches_its_bare_form(key, cell):
    keys = pd.Series([key.format(b=b) for b in BC])
    cells = pd.Index([cell.format(b=b) for b in BC[::-1]])
    assert counts_meta.match_cells(cells, keys).tolist() == [2, 1, 0]


def test_the_larger_of_two_libraries_in_a_table_is_the_one_joined():
    # 40 cells of library A, annotated beside 400 of library B that share 2 barcodes
    rng = np.random.default_rng(0)
    codes = ["".join(rng.choice(list("ACGT"), 16)) for _ in range(438)]
    ours, theirs = codes[:40], codes[38:]
    frame = pd.DataFrame(
        {
            "cell": [f"B_{c}-1" for c in theirs] + [f"A_{c}-1" for c in ours],
            "type": ["other"] * len(theirs) + ["mine"] * len(ours),
        }
    )
    obs = pd.DataFrame(index=[f"{c}-1" for c in ours])
    key, rows = counts_meta.locate(obs, frame)
    assert key == "cell"
    assert counts_meta.attach(obs, frame, key, rows)["type"].eq("mine").all()


def test_a_matrix_named_after_its_cell_and_gene_files_is_one_unit():
    # GSE132044
    stems = ["cortex_mm10", "pbmc_hg38"]
    names = [
        f"GSE132044_{s}_{part}"
        for s in stems
        for part in ("cell.tsv.gz", "count_matrix.mtx.gz", "gene.tsv.gz")
    ]
    units = _units([*names, "GSE132044_HEK293_PBMC_TPM_bulk.tsv.gz"])
    triplets = [u for u in units if u.fmt == "10x_mtx"]
    assert [u.label for u in triplets] == [
        "gse132044_cortex_mm10_count",
        "gse132044_pbmc_hg38_count",
    ]
    assert [[f.role.value for f in u.files] for u in triplets] == [
        ["mtx", "barcodes", "features"]
    ] * 2
    assert [f.name for f in triplets[1].files] == [
        "GSE132044_pbmc_hg38_count_matrix.mtx.gz",
        "GSE132044_pbmc_hg38_cell.tsv.gz",
        "GSE132044_pbmc_hg38_gene.tsv.gz",
    ]
    # the cell and gene files belong to the triplet
    assert [u.label for u in units if u.fmt == "table"] == [
        "GSE132044_HEK293_PBMC_TPM_bulk.tsv.gz"
    ]


def test_a_matrix_market_table_takes_its_named_cell_and_gene_files():
    # GSE178430: the cell file is annotation too
    units = _units(
        [
            "GSE178430_PBMCs_isolate_scRNAseq_cellMeta.txt.gz",
            "GSE178430_PBMCs_isolate_scRNAseq_counts.txt.gz",
            "GSE178430_PBMCs_isolate_scRNAseq_geneNames.txt.gz",
        ]
    )
    assert [u.fmt for u in units] == ["10x_mtx"]
    assert units[0].label == "GSE1"
    assert [f.name for f in units[0].metadata_files] == [
        "GSE178430_PBMCs_isolate_scRNAseq_cellMeta.txt.gz"
    ]


@pytest.mark.parametrize(
    "names",
    [
        # one file short of a triplet
        ["GSE1_counts.txt.gz", "GSE1_cells.txt.gz"],
        # two candidates for the genes
        [
            "GSE1_counts.txt.gz",
            "GSE1_cells.txt.gz",
            "GSE1_gene_ids.txt.gz",
            "GSE1_gene_names.txt.gz",
        ],
        # another stem's files
        ["GSE1_a_counts.txt.gz", "GSE1_b_cells.txt.gz", "GSE1_b_genes.txt.gz"],
    ],
)
def test_a_table_without_exactly_one_cell_and_gene_file_stays_a_table(names):
    assert "10x_mtx" not in [u.fmt for u in _units(names)]


def test_a_matrix_takes_10x_named_cell_and_gene_files_that_are_spare():
    units = _units(["GSE1_counts.txt.gz", "GSE1_barcodes.txt.gz", "GSE1_genes.txt.gz"])
    assert [u.fmt for u in units] == ["10x_mtx"]


def test_a_standard_triplet_is_not_regrouped_by_name():
    units = _units(
        [
            "GSM1.txt.gz",
            "GSM1_matrix.mtx.gz",
            "GSM1_barcodes.tsv.gz",
            "GSM1_features.tsv.gz",
        ],
        sample="GSM1",
    )
    (triplet,) = [u for u in units if u.fmt == "10x_mtx"]
    assert sorted(f.name for f in triplet.files) == [
        "GSM1_barcodes.tsv.gz",
        "GSM1_features.tsv.gz",
        "GSM1_matrix.mtx.gz",
    ]


def _named_triplet(tmp_path, matrix: str):
    cells = [f"Untreated_CD19_{'acgt'[i % 4] * 12}{i}" for i in range(3)]
    files = [
        _write(tmp_path / "GSE1_x_counts.txt", matrix),
        _write(
            tmp_path / "GSE1_x_cellMeta.txt",
            "cellBarcode\tCellType\n" + "".join(f"{c}\tCD19\n" for c in cells),
        ),
        _write(tmp_path / "GSE1_x_geneNames.txt", "LOC1\nMIR2\n"),
    ]
    units = group([_local(p) for p in files], "GSE1")
    assert [u.fmt for u in units] == ["10x_mtx"]
    return cells, _handle(tmp_path)._read(units[0])


def test_a_matrix_market_table_reads_with_names_and_annotation(tmp_path):
    pytest.importorskip("scipy")
    cells, m = _named_triplet(
        tmp_path,
        "%%MatrixMarket matrix coordinate integer general\n"
        "2 3 3\n1 1 5\n2 2 7\n1 3 2\n",
    )
    assert m.shape == (3, 2)
    assert list(m.obs.index) == cells, "the header of the cell file is not a cell"
    assert list(m.var.index) == ["LOC1", "MIR2"]
    assert m.obs["CellType"].tolist() == ["CD19"] * 3
    assert m.X.toarray().tolist() == [[5, 0], [0, 7], [2, 0]]


def test_a_dense_table_grouped_by_name_still_reads_as_a_table(tmp_path):
    _, m = _named_triplet(tmp_path, "gene\tc1\tc2\nLOC1\t5\t0\nMIR2\t0\t7\n")
    assert m.shape == (2, 2)
    assert list(m.var.index) == ["LOC1", "MIR2"]


def test_antibody_counts_do_not_outrank_the_genes():
    # GSE190570, GSE205320: BD Rhapsody deposits both, side by side
    for names in (
        ["GSE190570_Antibodies_Raw.csv.gz", "GSE190570_Genes_Raw.csv.gz"],
        ["GSE205320_Ab_raw.csv.gz", "GSE205320_Genes_raw.csv.gz"],
    ):
        preferred = [u.label for u in _units(names) if u.preferred]
        assert preferred == [names[1]]


def test_a_rhapsody_unit_reads_cells_from_rows_and_joins_its_vdj_table(tmp_path):
    # GSE330122
    banner = "####################\n## BD Rhapsody Targeted Analysis Pipeline\n####\n"
    counts = _write(
        tmp_path / "GSM1_p_DBEC_MolsPerCell.csv",
        banner + "Cell_Index,AIM2,ANXA5,BAX\n7980333,0,37,1\n6050742,2,0,9\n",
    )
    vdj = _write(
        tmp_path / "GSM1_p_VDJ_perCell.csv",
        banner + "Cell_Index,TCR_Paired_Chains\n6050742,True\n7980333,False\n",
    )
    units = group([_local(counts, "GSM1"), _local(vdj, "GSM1")], "GSE1")
    assert [(u.fmt, len(u.metadata_files)) for u in units] == [("table", 1)]
    m = _handle(tmp_path)._read(units[0])
    assert m.shape == (2, 3)
    assert list(m.obs.index) == ["7980333", "6050742"]
    assert list(m.var.index) == ["AIM2", "ANXA5", "BAX"]
    assert [str(v) for v in m.obs["TCR_Paired_Chains"]] == ["False", "True"]
    assert m.X.tolist() == [[0, 37, 1], [2, 0, 9]]


def test_a_numeric_column_other_than_cell_index_never_names_cells():
    obs = pd.DataFrame(index=pd.Index(["1", "2", "3"]))
    frame = pd.DataFrame({"row": [1, 2, 3], "type": ["a", "b", "c"]})
    assert counts_meta.locate(obs, frame)[0] is None
    assert counts_meta.locate(obs, frame.rename(columns={"row": "Cell_Index"}))[0]


def test_dots_for_dashes_is_tried_only_when_one_side_has_none():
    cells = pd.Index(["AAACCTGAGATCGATA.1", "AAACCTGAGCAGGTCA.1"])
    keys = pd.Index(["AAACCTGAGCAGGTCA-1", "AAACCTGAGATCGATA-1"])
    assert counts_meta.match_cells(cells, keys).tolist() == [1, 0]
    # both sides dotted: the dots mean something, so nothing is folded
    dotted = pd.Index(["s.1_AAACCTGAGATCGATA-1", "s.2_AAACCTGAGCAGGTCA-1"])
    forms = list(counts_meta._spellings(dotted, counts_meta.KeyForms(dotted), None))
    assert not any("-1_" in str(c) or "s-1" in str(c[0]) for c, _, _ in forms)


@pytest.mark.parametrize(
    "extra", ["pbmc_cell_metadata.tsv.gz", "pbmc_cells_meta.tsv.gz"]
)
def test_cell_metadata_beside_a_named_triplet_does_not_cost_the_matrix(extra):
    units = _units(
        ["pbmc_count_matrix.mtx.gz", "pbmc_cell.tsv.gz", "pbmc_gene.tsv.gz", extra]
    )
    (triplet,) = [u for u in units if u.fmt == "10x_mtx"]
    assert [f.name for f in triplet.files] == [
        "pbmc_count_matrix.mtx.gz",
        "pbmc_cell.tsv.gz",
        "pbmc_gene.tsv.gz",
    ]
    assert extra in [f.name for f in triplet.metadata_files]


def test_a_cell_file_and_a_gene_file_go_to_one_matrix_only():
    units = _units(
        [
            "GSE1_counts.txt.gz",
            "GSE1_counts.mtx.gz",
            "GSE1_cells.tsv.gz",
            "GSE1_genes.tsv.gz",
        ]
    )
    triplets = [u for u in units if u.fmt == "10x_mtx"]
    # the real .mtx, whichever is listed first. The table stays a table
    assert [u.files[0].name for u in triplets] == ["GSE1_counts.mtx.gz"]
    assert [u.label for u in units if u.fmt == "table"] == ["GSE1_counts.txt.gz"]


def test_of_a_standard_and_a_named_triplet_the_standard_one_is_preferred():
    units = _units(
        [
            "pbmc_counts.txt.gz",
            "pbmc_cell_info.txt",
            "pbmc_gene_names.txt",
            "pbmc_matrix.mtx.gz",
            "pbmc_barcodes.tsv.gz",
            "pbmc_features.tsv.gz",
        ]
    )
    (preferred,) = [u for u in units if u.preferred]
    assert "pbmc_matrix.mtx.gz" in [f.name for f in preferred.files]


def test_named_triplets_are_labelled_without_the_extension():
    names = [
        f"{s}{part}"
        for s in "ab"
        for part in (".mtx.gz", "_cells.tsv.gz", "_genes.tsv.gz")
    ]
    assert [u.label for u in _units(names)] == ["a", "b"]


def test_a_refresh_discards_the_part_file_too(tmp_path):
    handle = _handle(tmp_path)
    handle._cache.mkdir(parents=True)
    (handle._cache / "x.h5").write_bytes(b"old")
    (handle._cache / "x.h5.part").write_bytes(b"older")
    seen = {}

    def download_files(_urls, out_dir, **_kw):
        dest = out_dir / "x.h5"
        seen["part"] = dest.with_name(dest.name + ".part").exists()
        dest.write_bytes(b"new")

    handle._client = SimpleNamespace(
        download_files=download_files,
        fetch_geo_sample_detailed_metadata=None,
    )
    handle._fetch(["ftp://host/x.h5"], refresh=True)
    assert seen == {"part": False}
    assert (handle._cache / "x.h5").read_bytes() == b"new"


_BC = ["AAACCCAAGAACGTGC", "AAACCCAAGATGCGAC", "AAACCCAAGCCATGCC", "TTTGTCATCGGAGGTA"]


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        # GSE182227: the library before the barcode
        (
            [f"{lib}_{b}-1" for lib in ("OP10", "OP9GEX") for b in _BC],
            ["OP10"] * 4 + ["OP9GEX"] * 4,
        ),
        # a merged Seurat object: the library after it
        ([f"{b}-1_{i}" for i in (1, 2) for b in _BC], ["1"] * 4 + ["2"] * 4),
        # one library, a bare barcode, or a tag for every cell say nothing
        ([f"OP10_{b}-1" for b in _BC], None),
        ([f"{b}-1" for b in _BC], None),
        ([f"c{i}_{b}-1" for i, b in enumerate(_BC)], None),
        (["cell1", "cell2"], None),
        (
            [f"OP10_{_BC[0]}-1", f"{_BC[1]}-1", f"OP9_{_BC[2]}-1", f"OP9_{_BC[3]}-1"],
            None,
        ),
    ],
)
def test_library_tags(cells, expected):
    tags = counts_meta.library_tags(pd.Index(cells))
    assert (None if tags is None else tags.tolist()) == expected


def test_a_pooled_matrix_maps_its_cells_to_samples_by_the_tag_on_the_barcode(tmp_path):
    cells = [f"{lib}_{b}-1" for lib in ("OP10", "OP12") for b in _BC]
    files = _triplet(tmp_path, cells, stem="GSE1", sample=None)
    handle = _handle(tmp_path, sample_metadata=True)
    design = pd.DataFrame(
        {"title": ["OP10", "OP12"], "tissue": ["tumor", "normal"]},
        index=["GSM1", "GSM2"],
    )
    handle._design = design
    handle._gsm_fields = lambda: design[["title"]]
    m = handle._read(Unit("GSE1", "10x_mtx", files))
    assert m.obs["library"].tolist() == ["OP10"] * 4 + ["OP12"] * 4
    assert m.obs["sample"].tolist() == ["GSM1"] * 4 + ["GSM2"] * 4
    assert m.obs["tissue"].tolist() == ["tumor"] * 4 + ["normal"] * 4


def test_the_manifest_says_how_much_of_each_unit_is_on_disk(tmp_path):
    handle = _handle(tmp_path)
    handle._files = [_supp(f"GSM{i}_x.h5", f"GSM{i}") for i in (1, 2, 3)]
    handle._cache.mkdir(parents=True)
    (handle._cache / "GSM1_x.h5").write_bytes(b"whole")
    (handle._cache / "GSM2_x.h5.part").write_bytes(b"ha")
    states = handle.manifest().set_index("unit")["cached"].to_dict()
    assert states == {"GSM1": "cached", "GSM2": "partial", "GSM3": "missing"}


def test_key_spellings_kept_between_units_leave_the_join_unchanged():
    # one series table, two libraries: the second unit reuses the first's keys
    frame = pd.DataFrame(
        {
            "cell": [f"A_{BC[0]}-1", f"A_{BC[1]}-1", f"B_{BC[0]}-1", f"B_{BC[2]}-1"],
            "type": ["T", "B", "NK", "T"],
        }
    )
    lib_a = pd.DataFrame(index=[f"{BC[1]}-1", f"{BC[0]}-1"])
    lib_b = pd.DataFrame(index=[f"{BC[2]}-1", f"{BC[0]}-1"])
    kept: dict = {}
    for obs in (lib_a, lib_b, lib_a):
        key, rows = counts_meta.locate(obs, frame, None, kept)
        fresh_key, fresh_rows = counts_meta.locate(obs, frame)
        assert key == fresh_key == "cell"
        assert rows.tolist() == fresh_rows.tolist()
    assert counts_meta.locate(lib_a, frame, None, kept)[1].tolist() == [1, 0]
    assert counts_meta.locate(lib_b, frame, None, kept)[1].tolist() == [3, 2]
    assert set(kept) == {"cell"}


def _spatial_supp(name, sample="GSM1"):
    return SuppFile(f"{FTP}/{name}", classify(name), sample)


def test_grouping_attaches_spaceranger_assets_and_leaves_urls_alone():
    matrix = _spatial_supp("GSM1_square_008um_filtered_feature_bc_matrix.h5")
    assets = [
        "GSM1_square_008um_tissue_positions.parquet",
        "GSM1_square_016um_tissue_positions.parquet",
        "GSM1_scalefactors_json.json.gz",
        "GSM1_tissue_lowres_image.png.gz",
        "GSM1_tissue_hires_image.png.gz",
    ]
    other = _spatial_supp("GSM2_tissue_positions_list.csv.gz", "GSM2")
    files = [matrix, *(_spatial_supp(n) for n in assets), other]
    # the names still classify as files to skip
    assert {file_role(f.name) for f in files[1:]} == {"skip"}
    (unit,) = group(files, "GSE1")
    # its own bin only, lowres rather than hires, and no other sample's
    assert [f.name for f in unit.spatial_files] == [assets[0], assets[2], assets[3]]
    assert unit.urls == [matrix.url]


def test_a_tar_carries_its_spaceranger_assets_onto_the_unit_inside(tmp_path):
    counts = _handle(tmp_path)
    members = {
        **_WU,
        "CID1/spatial/tissue_positions_list.csv": (
            "CID1_AAAC,1,0,0,10,20\nCID1_AAAG,1,0,1,30,40\nCID1_AAAT,1,1,0,50,60\n"
        ),
    }
    unit = _tar_unit(tmp_path / "cache", members)
    unit.spatial_files = [_spatial_supp("GSM1_scalefactors_json.json")]
    inner = counts._expand_tar(unit)
    assert [f.name for f in inner.spatial_files] == [
        "GSM1_scalefactors_json.json",
        "CID1/spatial/tissue_positions_list.csv",
    ]
    (counts._cache / "GSM1_scalefactors_json.json").write_text("{}")
    obs = counts._read(inner).obs
    assert obs["pxl_col_in_fullres"].tolist() == [20, 40, 60]


def test_visium_hd_positions_reach_csv_with_their_values(tmp_path):
    duckdb = pytest.importorskip("duckdb")
    frame = pd.DataFrame(
        {
            "barcode": ["s_008um_00001_00002-1", "s_008um_00003_00004-1"],
            "in_tissue": [1, 0],
            "pxl_row_in_fullres": [10.123456789012345, 1e-7],
            "pxl_col_in_fullres": [30.0, 123456789.125],
        }
    )
    src = tmp_path / "tissue_positions.parquet"
    duckdb.connect().from_df(frame).write_parquet(str(src))
    dst = counts_meta.parquet_to_csv(src, tmp_path / "tissue_positions.csv")
    back = pd.read_csv(dst, float_precision="round_trip")
    pd.testing.assert_frame_equal(back, frame, check_dtype=False, check_exact=True)
