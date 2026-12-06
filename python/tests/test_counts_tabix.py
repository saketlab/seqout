import gzip
import os
import subprocess
from pathlib import Path

import pytest

from seqout.counts_tabix import index_fragments


def test_plain_gzip_sorted_by_barcode_is_sorted_bgzipped_and_indexed(
    tmp_path: Path,
) -> None:
    pysam = pytest.importorskip("pysam")
    path = tmp_path / "x_fragments.bed.gz"
    with gzip.open(path, "wt") as fh:
        fh.write(
            "chr2\t500\t600\tAAAC\t1\n"
            "chr1\t300\t400\tAAAC\t2\n"
            "chr1\t100\t200\tCCCG\t1\n"
            "chr10\t50\t90\tCCCG\t1\n"
        )

    out = index_fragments(path)

    assert out == tmp_path / "x_fragments.bed.sorted.gz"
    assert Path(f"{out}.tbi").exists()
    assert not (tmp_path / "x_fragments.bed.sorted").exists()
    hits = list(pysam.TabixFile(str(out)).fetch("chr1", 0, 1000))
    assert hits == ["chr1\t100\t200\tCCCG\t1", "chr1\t300\t400\tAAAC\t2"]
    # a second call reuses the index
    assert index_fragments(path) == out


def test_sorted_bgzip_is_indexed_in_place(tmp_path: Path) -> None:
    pysam = pytest.importorskip("pysam")
    plain = tmp_path / "y_fragments.tsv"
    plain.write_text("chr1\t100\t200\tCCCG\t1\nchr1\t300\t400\tAAAC\t2\n")
    path = Path(pysam.tabix_compress(str(plain), f"{plain}.gz") or f"{plain}.gz")

    assert index_fragments(path) == path
    assert Path(f"{path}.tbi").exists()


UNSORTED = (
    "chr2\t500\t600\tAAAC\t1\nchr1\t1000\t1100\tAAAC\t2\nchr1\t200\t300\tCCCG\t1\n"
)
SORTED_CHR1 = ["chr1\t200\t300\tCCCG\t1", "chr1\t1000\t1100\tAAAC\t2"]


def _gz(path: Path, text: str) -> Path:
    with gzip.open(path, "wt") as fh:
        fh.write(text)
    return path


def test_in_memory_sort_orders_by_numeric_start_and_drops_comments(
    tmp_path: Path,
) -> None:
    from seqout.counts_tabix import _sort_in_memory

    src = _gz(tmp_path / "x.tsv.gz", "# id=GSM1\n" + UNSORTED)
    dest = tmp_path / "x.tsv"
    _sort_in_memory(src, dest)
    assert dest.read_text().splitlines() == [*SORTED_CHR1, "chr2\t500\t600\tAAAC\t1"]


@pytest.mark.skipif(os.name != "posix", reason="the on-disk sort needs sort and gzip")
def test_on_disk_sort_orders_by_numeric_start(tmp_path: Path) -> None:
    from seqout.counts_tabix import _sort_fragments

    dest = tmp_path / "x.tsv"
    _sort_fragments(_gz(tmp_path / "x.tsv.gz", UNSORTED), dest)
    assert dest.read_text().splitlines()[:2] == SORTED_CHR1


@pytest.mark.skipif(os.name != "posix", reason="the on-disk sort needs sort and gzip")
def test_truncated_file_stops_the_sort(tmp_path: Path) -> None:
    from seqout.counts_tabix import _sort_fragments

    full = _gz(tmp_path / "full.tsv.gz", UNSORTED * 2000).read_bytes()
    cut = tmp_path / "cut.tsv.gz"
    cut.write_bytes(full[: len(full) // 2])
    with pytest.raises(subprocess.CalledProcessError):
        _sort_fragments(cut, tmp_path / "x.tsv")


def test_cellranger_header_does_not_stop_the_index(tmp_path: Path) -> None:
    pysam = pytest.importorskip("pysam")
    path = _gz(tmp_path / "h_fragments.tsv.gz", "# id=GSM1\n" + UNSORTED)
    out = index_fragments(path)
    assert list(pysam.TabixFile(str(out)).fetch("chr1", 0, 5000)) == SORTED_CHR1


@pytest.mark.parametrize("suffix", ["", ".bz2", ".xz"])
def test_fragments_that_are_not_gzip_are_sorted_and_listed(
    tmp_path: Path, suffix: str
) -> None:
    import bz2
    import lzma

    from seqout.counts_tabix import _sort_fragments, fragment_barcodes

    pack = {"": bytes, ".bz2": bz2.compress, ".xz": lzma.compress}[suffix]
    src = tmp_path / f"x_fragments.tsv{suffix}"
    src.write_bytes(pack(UNSORTED.encode()))
    dest = tmp_path / "sorted.tsv"
    _sort_fragments(src, dest)
    assert dest.read_text().splitlines()[:2] == SORTED_CHR1
    assert fragment_barcodes(src) == ["AAAC", "CCCG"]
