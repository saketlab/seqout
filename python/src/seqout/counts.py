"""
Read a GEO accession as a counts matrix.

Downloads start only when raw(), matrix(), or anndata() is called.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import logging
import re
import shutil
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self

import numpy as np
import pandas as pd
import requests

from seqout import counts_meta
from seqout.counts_io import _compression, _gunzip_beside, _open, describe_metadata
from seqout.counts_model import (
    CountMatrix,
    SuppFile,
    Unit,
    _unit_rank,
    check_hdf5_complete,
    detect_spatial_coords,
    group,
    gsm_in,
    infer_kind,
    match_gsm,
    modality_of,
    spatial_for,
)
from seqout.counts_names import (
    Role,
    _require,
    bare_name,
    classify,
    is_fragments,
    is_spatial_asset,
    is_spatial_positions,
    spatial_asset_name,
)
from seqout.counts_rds import read_rds
from seqout.counts_readers import (
    is_matrix_market,
    pick_by_length,
    read_10x_h5,
    read_10x_mtx,
    read_dcc,
    read_h5ad,
    read_h5mu,
    read_h5mu_modalities,
    read_loom,
    read_rcc,
    read_table,
)
from seqout.counts_tabix import fragment_barcodes, index_fragments
from seqout.exception import SeqoutError
from seqout.helpers import partial_paths
from seqout.utils import sample_frame

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

_ASSAY_FEATURE_TYPE = {
    "rna": "Gene Expression",
    "adt": "Antibody Capture",
    "hto": "Antibody Capture",
    "atac": "Peaks",
}
_FEATURE_TYPE_MODALITY = {
    "gene expression": "rna",
    "antibody capture": "adt",
    "multiplexing capture": "hto",
    "peaks": "atac",
}
_MODAL_ORDER = ("rna", "adt", "hto", "atac")
_FROM_ASSAY = object()


def _unwrap_single_tar(path: Path) -> Path:
    """Unwrap a tar file that holds one readable member (e.g. matrix.mtx.tar.gz)."""
    stem = bare_name(path.name)
    if not stem.endswith((".tar", ".tgz")):
        return path
    dest = Path(f"{path}.unwrapped")
    if not dest.exists():
        tmp = Path(tempfile.mkdtemp(dir=path.parent))
        try:
            with tarfile.open(path, mode="r|*") as tf:
                for m in tf:
                    if m.isfile():
                        tf.extract(m, tmp, filter="data")
            tmp.rename(dest)
        except (tarfile.TarError, OSError):
            shutil.rmtree(tmp, ignore_errors=True)
            return path
    members = [
        p
        for p in sorted(dest.rglob("*"))
        if p.is_file() and classify(p.name) is not Role.Skip
    ]
    return members[0] if len(members) == 1 else path


def _draw(n: int, max_cells: int | None, rng: np.random.Generator) -> np.ndarray | None:
    """Sorted positions of the cells kept under the cap, or None when all are."""
    if max_cells is None or n <= max_cells:
        return None
    return np.sort(rng.choice(n, max_cells, replace=False))


# a file of a GEA experiment, by the directory that holds it
_GEA_FILE = re.compile(r"/(E-GEAD-\d+)/[^/]+$")


class SeqoutCounts:
    """
    Lazy reader for GEO, ArrayExpress and DDBJ GEA counts matrices.

    Args:
        accession: A GSE or GSM (equivalent to gse= or gsm=), or an
            ArrayExpress or DDBJ GEA experiment (E-MTAB-*, E-GEAD-*).
        gse: GEO series accession.
        gsm: GEO sample accession.
        client: Existing API client. The parquet backend is unsupported for counts.
        cache_dir: Download cache. Defaults to ~/.cache/seqout/counts/<accession>.
        assay: Preferred assay for multi-assay samples or R objects. Also sets
            10x feature rows unless feature_type overrides it.
        feature_type: 10x feature class to keep. None keeps every row.
        progress: Show download and read progress. False silences it.
        sample_metadata: Attach study-level sample characteristics to obs.

    """

    def __init__(
        self,
        accession: str | None = None,
        *,
        gse: str | None = None,
        gsm: str | None = None,
        client: Any = None,
        cache_dir: Path | str | None = None,
        feature_type: str | None | object = _FROM_ASSAY,
        assay: str | None = "rna",
        progress: bool = True,
        sample_metadata: bool = True,
    ) -> None:
        acc = accession or gse or gsm
        if not acc:
            msg = "pass an accession, gse= or gsm="
            raise ValueError(msg)
        if sum(x is not None for x in (accession, gse, gsm)) > 1:
            msg = "pass only one of accession, gse=, gsm="
            raise ValueError(msg)

        self.accession = acc.strip().upper()
        if not re.fullmatch(r"(?:GSE|GSM|E-[A-Z]{4}-)\d+", self.accession):
            msg = (
                f"{self.accession}: only GEO (GSE, GSM), ArrayExpress and DDBJ GEA "
                "(E-*) accessions carry counts files"
            )
            raise ValueError(msg)

        if client is not None and not hasattr(
            client, "fetch_geo_sample_detailed_metadata"
        ):
            msg = (
                f"{type(client).__name__} cannot back SeqoutListCounts: it has no "
                "fetch_geo_sample_detailed_metadata. Pass a client from "
                "connect('api') or connect('parquet'), or omit client= to open one."
            )
            raise TypeError(msg)

        self.assay = assay
        self.progress = progress
        self.sample_metadata = sample_metadata
        self.feature_type = (
            _ASSAY_FEATURE_TYPE.get(assay or "")
            if feature_type is _FROM_ASSAY
            else feature_type
        )
        self._client = client
        self._owns_client = client is None
        self._cache = Path(
            cache_dir or Path.home() / ".cache" / "seqout" / "counts" / self.accession
        )
        self._n_samples = 0
        # a sidecar's frame, and the key spellings of its columns, read once
        self._meta_cache: dict[
            Path, tuple[pd.DataFrame, dict[str, counts_meta.KeyForms]]
        ] = {}
        self._samples: list[Any] = []
        self._design: pd.DataFrame | None = None
        self._files: list[SuppFile] | None = None
        self._units: list[Unit] | None = None

    def __repr__(self) -> str:
        n = len(self._units) if self._units is not None else "?"
        return f"SeqoutListCounts({self.accession}, {n} unit(s))"

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the client when this object opened it."""
        if self._owns_client and self._client is not None:
            self._client.close()
            self._client = None

    @property
    def client(self) -> Any:
        """The API client, opened on first use when none was passed in."""
        if self._client is None:
            from seqout.seqout import connect  # noqa: PLC0415, avoids an import cycle

            self._client = connect("api")
        return self._client

    def files(self) -> list[SuppFile]:
        """Every candidate supplementary file, unfiltered by readability."""
        if self._files is None:
            self._files = self._resolve()
        return self._files

    def _resolve(self) -> list[SuppFile]:
        def valid_url(u: object) -> bool:
            return isinstance(u, str) and u.strip().lower().startswith(
                ("http://", "https://", "ftp://", "file:")
            )

        sq = self.client
        if self.accession.startswith("GSM"):
            # a GSM lists only its own files, and a series _RAW.tar is series scope
            s = sq.fetch_geo_sample_detailed_metadata(self.accession).sample
            self._samples = [s]
            return [
                SuppFile(u, classify(u), self.accession, s.platform_ref)
                for u in (s.supplementary_data or [])
                if valid_url(u)
            ]

        if self.accession.startswith("E-"):
            return self._resolve_experiment()

        out: list[SuppFile] = []
        samples = list(sq.fetch_samples(self.accession))
        self._samples = samples
        self._n_samples = len(samples)
        for s in samples:
            out += [
                SuppFile(u, classify(u), s.accession, s.platform_ref)
                for u in (s.supplementary_data or [])
                if valid_url(u)
            ]

        # a mixed series carries its bulk matrix here and single-cell ones per sample
        meta = sq.fetch_project_metadata(self.accession)
        seen = {f.url for f in out}
        out += [
            SuppFile(u, classify(u), None, None)
            for u, _ in (meta.supplementary_data or [])
            if valid_url(u) and u not in seen
        ]

        return out

    def _resolve_experiment(self) -> list[SuppFile]:
        """Files of an ArrayExpress or GEA experiment, which no sample owns."""
        sq = self.client
        # the file list comes first: it refuses the Parquet backend
        listed = sq.fetch_supplementary_files(self.accession).files
        try:
            self._samples = list(sq.fetch_samples(self.accession))
        except (ValueError, SeqoutError) as e:
            # an experiment without a sample table still has files
            logger.debug("no sample table for %s: %s", self.accession, e)
        self._n_samples = len(self._samples)
        # a GEA raw tarball outranks the processed one
        return [
            SuppFile(f.url, classify(f.url), None, None)
            for f in listed
            if not f.url.rsplit("/", 1)[-1].startswith("raw_data_files.")
        ]

    def _unzip_gea(self, want: dict[str, Path]) -> None:
        """
        Take the files of a GEA experiment out of its archives.

        GEA lists each file under its own URL, but serves only
        `<accession>.processed.zip` and `<accession>.raw.zip`. The per-file
        URLs answer 404.
        """
        missing = {
            u: p
            for u, p in want.items()
            if _GEA_FILE.search(u) and not u.endswith(".zip") and not p.exists()
        }
        if not missing:
            return
        first = next(iter(missing))
        accession = _GEA_FILE.search(first).group(1)  # type: ignore[union-attr]
        by_name = {p.name: p for p in missing.values()}
        for kind in ("processed", "raw"):
            if not by_name:
                return
            url = f"{first.rsplit('/', 1)[0]}/{accession}.{kind}.zip"
            archive = self._path_for(url)
            if not archive.exists():
                try:
                    self._fetch_missing([url], show=self.progress)
                except (OSError, SeqoutError, requests.RequestException) as e:
                    # an experiment can have only one of the two archives
                    logger.debug("no %s archive for %s: %s", kind, accession, e)
                    continue
            try:
                zf = zipfile.ZipFile(archive)
            except zipfile.BadZipFile:
                # a truncated archive fails every later call
                archive.unlink()
                raise
            with zf:
                for member in zf.infolist():
                    dest = by_name.get(Path(member.filename).name)
                    if dest is None or member.is_dir():
                        continue
                    # a partial copy must not pass for the file
                    part = dest.with_name(dest.name + ".unzip")
                    with zf.open(member) as src, part.open("wb") as out:
                        shutil.copyfileobj(src, out, 1 << 20)
                    part.replace(dest)
                    del by_name[dest.name]
        if by_name:
            msg = (
                f"{sorted(by_name)} in neither the processed nor the raw archive "
                f"of {accession}"
            )
            raise SeqoutError(msg)

    def units(self, *, preferred_only: bool = True) -> list[Unit]:
        """
        Readable matrix units, preferred per sample by default.

        preferred_only=False returns alternates such as 10x h5 plus mtx triplet.
        """
        if self._units is None:
            self._units = group(
                [
                    f
                    for f in self.files()
                    if f.role != Role.Skip or is_spatial_asset(f.name)
                ],
                self.accession,
                self.assay,
            )
        if preferred_only:
            return [u for u in self._units if u.preferred]
        return self._units

    def manifest(self, *, preferred_only: bool = False) -> pd.DataFrame:
        """DataFrame of readable units and backing files, before download."""
        # one list of the cache serves every unit
        on_disk = (
            {p.name for p in self._cache.iterdir()} if self._cache.is_dir() else set()
        )
        return pd.DataFrame(
            [
                {
                    "unit": u.label,
                    "sample": u.sample,
                    "platform": u.platform,
                    "assay": modality_of(u),
                    "format": u.fmt,
                    "preferred": u.preferred,
                    "has_metadata": u.has_metadata,
                    "cached": self._cache_state(u, on_disk),
                    "n_files": len(u.files),
                    "files": ", ".join(f.name for f in u.files),
                    "metadata_files": ", ".join(f.name for f in u.metadata_files),
                }
                for u in self.units(preferred_only=preferred_only)
            ]
        )

    def _cache_state(self, unit: Unit, on_disk: set[str]) -> str:
        """How much of a unit is on disk: "cached", "partial" or "missing"."""

        def have(p: Path) -> bool:
            # a file: URL names an extracted tar member, outside the list
            return p.name in on_disk if p.parent == self._cache else p.exists()

        paths = [self._path_for(u) for u in unit.urls]
        if all(have(p) for p in paths):
            return "cached"
        started = any(have(q) for p in paths for q in (p, *partial_paths(p)))
        return "partial" if started else "missing"

    def _select(self, sample: str | list[str] | None) -> list[Unit]:
        if sample is None:
            return self.units()
        if not isinstance(sample, str):
            picked = {u.label: u for s in sample for u in self._select(s)}
            return list(picked.values())
        key = sample.strip()
        # exact unit labels have selection priority within a sample
        want = key.upper()
        exact = next(
            (u for u in self.units(preferred_only=False) if u.label.upper() == want),
            None,
        )
        if exact is not None:
            return [exact]
        if key.lower() == "first":
            preferred = self.units()
            if not preferred:
                msg = f"no readable units in {self.accession}; see .manifest()"
                raise KeyError(msg)
            return [preferred[0]]
        hits = [u for u in self.units() if (u.sample or "").upper() == want]
        if not hits:
            msg = f"no unit for {sample!r}; see .manifest()"
            raise KeyError(msg)
        return hits

    def _one(self, sample: str | None) -> Unit:
        """Return the single selected unit, or raise and say how to disambiguate."""
        units = self._select(sample)
        if len(units) > 1:
            msg = (
                f"{self.accession} has {len(units)} units; pass sample= or use "
                f".matrices(). See .manifest()."
            )
            raise ValueError(msg)
        if not units:
            msg = f"no readable units in {self.accession}; see .manifest()"
            raise KeyError(msg)
        return units[0]

    def raw(
        self,
        sample: str | list[str] | None = None,
        *,
        refresh: bool = False,
        progress: bool | None = None,
    ) -> list[Path]:
        """Download the files that back the selected units and return their paths."""
        return self._fetch(
            self._urls(self._select(sample)), refresh=refresh, progress=progress
        )

    def _find_fragments(
        self, sample: str | list[str] | None, *, fallback_series: bool = False
    ) -> pd.DataFrame:
        files = self.files()
        urls = {f.url for f in files}
        picked = [sample] if isinstance(sample, str) else sample
        want = None if picked is None else {s.strip().upper() for s in picked}
        all_frags = sorted(
            (f for f in files if is_fragments(f.name)),
            key=lambda f: (f.sample or "", f.name),
        )
        hits = [
            f for f in all_frags if want is None or (f.sample or "").upper() in want
        ]
        if not hits and fallback_series and want is not None:
            hits = [f for f in all_frags if f.sample is None]
        return pd.DataFrame(
            {
                "sample": [f.sample for f in hits],
                "file": [f.name for f in hits],
                "url": [f.url for f in hits],
                "indexed": [
                    f"{f.url}.tbi" in urls or f"{f.url}.tbi.gz" in urls for f in hits
                ],
                "path": [
                    p if (p := self._path_for(f.url)).exists() else None for f in hits
                ],
            }
        )

    def _download_fragments_frame(
        self,
        out: pd.DataFrame,
        *,
        refresh: bool = False,
        progress: bool | None = None,
    ) -> pd.DataFrame:
        if out.empty:
            return out
        all_urls = {f.url for f in self.files()}
        frag_urls = list(out["url"])
        index_urls: list[str] = []
        for u, has_idx in zip(out["url"], out["indexed"], strict=True):
            if not has_idx:
                continue
            index_urls.append(f"{u}.tbi" if f"{u}.tbi" in all_urls else f"{u}.tbi.gz")
        paths = self._fetch(frag_urls + index_urls, refresh=refresh, progress=progress)
        # GEO gzips .tbi into .tbi.gz. Decompress beside the fragments file for tabix
        for idx_path in paths[len(frag_urls) :]:
            if idx_path.name.lower().endswith(".tbi.gz") and idx_path.exists():
                _gunzip_beside(idx_path)
        out = out.copy()
        out["path"] = paths[: len(frag_urls)]
        return out

    @staticmethod
    def _index_fragments_frame(out: pd.DataFrame) -> pd.DataFrame:
        todo = [
            i
            for i, (has_idx, path) in enumerate(
                zip(out["indexed"], out["path"], strict=True)
            )
            if not has_idx and path is not None and Path(path).exists()
        ]
        if not todo:
            return out
        if importlib.util.find_spec("pysam") is None:
            logger.warning(
                "install pysam (the atac extra) to index the fragments files"
            )
            return out
        out = out.copy()
        for i in todo:
            out.iloc[i, out.columns.get_loc("path")] = index_fragments(
                Path(out["path"].iloc[i])
            )
            out.iloc[i, out.columns.get_loc("indexed")] = True
        return out

    def fragments(
        self,
        sample: str | list[str] | None = None,
        *,
        download: bool = False,
        index: bool = True,
        refresh: bool = False,
        progress: bool | None = None,
    ) -> pd.DataFrame:
        """
        ATAC fragments files. download=True fetches them.

        Columns: sample, file, url, indexed and path (None until downloaded).
        A download adds cells: for each file, a frame of the study's deposited
        per-cell annotation, one row per barcode the table names, indexed by
        the barcode as it is in the file. None when the study deposits no
        such table.
        A deposited .tbi is fetched beside its file (and a .tbi.gz is
        decompressed to .tbi). Otherwise index=True builds one after the
        download, with pysam (the `atac` extra). A file that is not bgzipped
        or not sorted by coordinate is first copied to `<name>.sorted.gz`,
        and path names that copy.
        """
        out = self._find_fragments(sample)
        if out.empty:
            logger.warning(
                "%s lists no fragments file; only ATAC and multiome studies ship one",
                self.accession,
            )
            return out
        if not download:
            return out.copy()
        out = self._download_fragments_frame(out, refresh=refresh, progress=progress)
        if index:
            out = self._index_fragments_frame(out)
        out["cells"] = self._fragments_cells(out, refresh=refresh, progress=progress)
        return out

    def _fragments_cells(
        self,
        out: pd.DataFrame,
        *,
        refresh: bool = False,
        progress: bool | None = None,
    ) -> list[pd.DataFrame | None]:
        """
        Each fragments file's cells, annotated from the study's deposited tables.

        Keeps only the barcodes a table names; the rest are background.
        """
        units = self.units(preferred_only=False)
        cells: list[pd.DataFrame | None] = []
        for sample, path in zip(out["sample"], out["path"], strict=True):
            files = {
                f.url: f
                for u in units
                if u.sample is None or u.sample == sample
                for f in u.metadata_files
            }
            if not files or path is None:
                cells.append(None)
                continue
            self._fetch(list(files), refresh=refresh, progress=progress)
            obs = pd.DataFrame(index=pd.Index(fragment_barcodes(Path(path))))
            unit = Unit(
                label=Path(path).name,
                fmt="table",
                files=[],
                sample=sample,
                metadata_files=list(files.values()),
            )
            obs = self._merge_metadata(unit, obs)
            cells.append(None if obs.empty else obs[obs.notna().any(axis=1)])
        return cells

    @staticmethod
    def _urls(units: list[Unit]) -> list[str]:
        return sorted({u for unit in units for u in unit.urls})

    def _path_for(self, url: str) -> Path:
        # an extracted tar member is already on disk, under its own directory
        if url.startswith("file:"):
            return Path.from_uri(url)
        return self._cache / url.rsplit("/", 1)[-1]

    def _fetch(
        self, urls: list[str], *, refresh: bool = False, progress: bool | None = None
    ) -> list[Path]:
        self._cache.mkdir(parents=True, exist_ok=True)
        want = {u: self._path_for(u) for u in urls}
        if refresh:
            for p in want.values():
                # or the download resumes from the bytes of the old copy
                for path in (p, *partial_paths(p)):
                    path.unlink(missing_ok=True)
        self._unzip_gea(want)
        missing = [u for u, p in want.items() if not p.exists()]
        show = self.progress if progress is None else progress
        self._fetch_missing(missing, show=show)

        for url, path in want.items():
            check_hdf5_complete(path, url)
        return list(want.values())

    def _fetch_missing(self, missing: list[str], *, show: bool) -> None:
        if not missing:
            return
        logger.info("downloading %d file(s) to %s", len(missing), self._cache)
        # NCBI throttles high connection fanout, so the maximum is 8 workers
        self.client.download_files(
            missing, self._cache, num_workers=min(8, len(missing)), with_pbar=show
        )

    @staticmethod
    def _subsample_cm(
        cm: CountMatrix, max_cells: int | None, rng: np.random.Generator
    ) -> CountMatrix:
        idx = _draw(cm.obs.shape[0], max_cells, rng)
        if idx is None:
            return cm
        return dataclasses.replace(
            cm,
            X=cm.X[idx],
            obs=cm.obs.iloc[idx].copy(),
            spatial_coords=(
                cm.spatial_coords[idx] if cm.spatial_coords is not None else None
            ),
        )

    def matrices(
        self,
        sample: str | list[str] | None = None,
        *,
        max_cells: int | None = None,
        seed: int | None = None,
        progress: bool | None = None,
        genes: Iterable[str] | None = None,
    ) -> dict[str, CountMatrix]:
        """
        Every selected unit read into a CountMatrix, keyed by unit label.

        `genes` keeps only the named features, by name or by any text column
        of `var`. A unit with none of them is skipped with a warning.

        When `max_cells` is set, each unit is subsampled right after the read
        so unchosen cells are freed before the next unit is loaded.
        """
        return self._matrices(
            sample, max_cells=max_cells, seed=seed, progress=progress, genes=genes
        )

    def _matrices(
        self,
        sample: str | list[str] | None,
        *,
        max_cells: int | None,
        seed: int | None,
        progress: bool | None,
        genes: Iterable[str] | None = None,
        feature_type: Any = _FROM_ASSAY,
    ) -> dict[str, CountMatrix]:
        """Read the selected units. feature_type overrides the object's for one call."""
        units = self._select(sample)
        show = self.progress if progress is None else progress
        # download_files parallelises only within a single call.
        if len(units) > 1:
            spatial_urls = [f.url for u in units for f in u.spatial_files]
            self._fetch(sorted({*self._urls(units), *spatial_urls}), progress=show)

        # tqdm.auto probes ipywidgets at import time and warns in notebooks.
        from tqdm.auto import tqdm  # noqa: PLC0415

        rng = np.random.default_rng(seed) if max_cells is not None else None
        wanted = _wanted_genes(genes)
        out: dict[str, CountMatrix] = {}
        for unit in tqdm(
            units,
            desc="reading",
            unit="unit",
            disable=None if show and len(units) > 1 else True,
        ):
            try:
                # subset here, so that no more than one whole unit is in memory
                cm = self._read(unit, progress=show, feature_type=feature_type)
                cm = _keep_genes(cm, wanted)
                if rng is not None:
                    cm = self._subsample_cm(cm, max_cells, rng)
                out[unit.label] = cm
            except Exception as e:
                logger.warning("could not read %s: %s", unit.label, e)
        return out

    def matrix(
        self,
        sample: str | None = None,
        *,
        max_cells: int | None = None,
        seed: int | None = None,
        progress: bool | None = None,
        genes: Iterable[str] | None = None,
    ) -> CountMatrix:
        """
        Read the single selected unit. Raises when the selection is ambiguous.

        Pass `sample="first"` on a multi-unit study to inspect the first
        preferred unit and not download the rest of the series.
        """
        unit = self._one(sample)
        show = self.progress if progress is None else progress
        self._fetch(unit.urls, progress=show)
        wanted = _wanted_genes(genes)
        cm = _keep_genes(self._read(unit, progress=show), wanted)
        if max_cells is not None:
            cm = self._subsample_cm(cm, max_cells, np.random.default_rng(seed))
        return cm

    def anndata(
        self,
        sample: str | list[str] | None = None,
        *,
        concat: bool = True,
        max_cells: int | None = None,
        seed: int | None = None,
        join: Literal["inner", "outer"] = "inner",
        fragments: bool = False,
        progress: bool | None = None,
        genes: Iterable[str] | None = None,
        gene_names: bool = True,
    ) -> Any:
        """
        Read selected units as AnnData.

        `genes` keeps only the named features, by `var_names` or by any text
        `var` column (a symbol where the names are Ensembl ids). The whole
        file is still downloaded and read.

        `gene_names=True` names the features by the `gene_name` column of the
        files. The identifier stays in `var`, and a name that two features
        share is made unique.

        Multiple units concatenate on shared features (or union with join="outer")
        with a sample column. Pass fragments=True on ATAC or multiome studies to
        download fragments files and attach their paths under
        `adata.uns["files"]["fragments"]` and `adata.uns["seqout"]["fragments"]`.
        """
        adata = self._bound(
            sample,
            concat=concat,
            max_cells=max_cells,
            seed=seed,
            join=join,
            progress=progress,
            genes=genes,
        )
        self._attach_anndata_fragments(
            adata, sample, download=fragments, progress=progress
        )
        if gene_names:
            _use_gene_names(adata)
        return adata

    def _bound(
        self,
        sample: str | list[str] | None,
        *,
        concat: bool = True,
        join: Literal["inner", "outer"] = "inner",
        **read: Any,
    ) -> Any:
        """Read the selected units into one AnnData, before fragments are attached."""
        mats = self._matrices(sample, **read)
        if not mats:
            msg = f"nothing readable in {self.accession}; see .manifest()"
            raise ValueError(msg)
        if len(mats) == 1:
            return next(iter(mats.values())).to_anndata()
        if not concat:
            msg = f"{len(mats)} units; pass sample= or concat=True"
            raise ValueError(msg)
        adata = bind_counts(mats, join=join)
        adata.uns.setdefault("seqout", {"accession": self.accession})
        return adata

    def _attach_anndata_fragments(
        self,
        adata: Any,
        sample: str | list[str] | None,
        *,
        download: bool,
        progress: bool | None,
    ) -> None:
        frags = self._find_fragments(sample, fallback_series=True)
        if frags.empty:
            return
        if download:
            frags = self._index_fragments_frame(
                self._download_fragments_frame(frags, progress=progress)
            )
        records = [
            {
                "sample": r["sample"],
                "file": r["file"],
                "url": r["url"],
                "indexed": bool(r["indexed"]),
                "path": str(r["path"]) if r["path"] is not None else None,
            }
            for r in frags.to_dict("records")
        ]
        adata.uns.setdefault("seqout", {})["fragments"] = records
        on_disk = [r for r in records if r["path"] is not None]
        if on_disk:
            adata.uns["files"] = {
                "fragments": (
                    on_disk[0]["path"]
                    if len(on_disk) == 1
                    else {r["sample"] or r["file"]: r["path"] for r in on_disk}
                )
            }

    def modalities(
        self,
        sample: str | list[str] | None = None,
        *,
        max_cells: int | None = None,
        seed: int | None = None,
        fragments: bool = False,
        progress: bool | None = None,
        genes: Iterable[str] | None = None,
        gene_names: bool = True,
    ) -> dict[str, Any]:
        """
        Read all modalities of a multimodal study into `{modality: AnnData}`.

        Supports multi-unit samples (e.g. CITE-seq RNA + ADT), 10x multiome
        feature classes (`Gene Expression` + `Peaks`), and `.h5mu` files.
        `genes`, when given, subsets the RNA modality (`"rna"`), and
        `gene_names=True` names its features as `anndata()` does.
        """
        _require("anndata")
        show = self.progress if progress is None else progress
        selected = self._select(sample)
        wanted = _wanted_genes(genes)

        mods = self._modal_h5mu(selected, wanted, show=show)
        capped = False
        if mods is None:
            mods = self._modal_per_sample(
                sample, selected, wanted, max_cells=max_cells, seed=seed, show=show
            )
            capped = mods is not None
        lead = None
        if mods is None:
            lead = self._bound(
                sample, max_cells=max_cells, seed=seed, progress=show, feature_type=None
            )
            capped = True
            mods = self._modal_feature_classes(lead, wanted)
        if mods is not None:
            mods = self._align_modal_anndatas(
                mods,
                sample=sample,
                max_cells=None if capped else max_cells,
                seed=seed,
                fragments=fragments,
                progress=progress,
            )
        else:
            # one modality: each unit was already capped inside _bound()
            if wanted is not None:
                lead = _keep_genes_adata(lead, wanted)
            self._attach_anndata_fragments(
                lead, sample, download=fragments, progress=progress
            )
            mods = {self.assay or "rna": lead}
        if gene_names and "rna" in mods:
            _use_gene_names(mods["rna"])
        return mods

    def _modal_h5mu(
        self, selected: list[Unit], wanted: set[str] | None, *, show: bool
    ) -> dict[str, Any] | None:
        """One .h5mu with several /mod groups."""
        if len(selected) != 1 or selected[0].fmt != "h5mu":
            return None
        unit = selected[0]
        self._fetch(unit.urls, progress=show)
        out: dict[str, Any] = {}
        raw_mods = read_h5mu_modalities(self._path_for(unit.files[0].url))
        for mod_name, a in raw_mods.items():
            # the modality keeps its own slots and takes the unit's obs and kind
            cm = self._finish(unit, a.X, a.obs, a.var)
            a.obs = cm.obs
            a.uns["seqout"] = cm.provenance()
            out[mod_name] = (
                _keep_genes_adata(a, wanted)
                if wanted is not None and mod_name == "rna"
                else a
            )
        return out

    def _modal_per_sample(
        self,
        sample: str | list[str] | None,
        selected: list[Unit],
        wanted: set[str] | None,
        *,
        max_cells: int | None = None,
        seed: int | None = None,
        show: bool,
    ) -> dict[str, Any] | None:
        """One unit per modality in a sample (RNA + ADT per GSM)."""
        all_units = self.units(preferred_only=False)
        if sample is not None:
            want = {u.label.upper() for u in selected} | {
                u.sample.upper() for u in selected if u.sample
            }
            all_units = [
                u
                for u in all_units
                if u.label.upper() in want or (u.sample or "").upper() in want
            ]
        mod_units = [(u, m) for u in all_units if (m := modality_of(u)) is not None]
        if not mod_units or any(u.sample is None for u, _ in mod_units):
            return None
        by_samp: dict[str, set[str]] = {}
        for u, m in mod_units:
            by_samp.setdefault(str(u.sample), set()).add(m)
        shared_mods = set.intersection(*by_samp.values())
        if len(shared_mods) < 2:  # noqa: PLR2004
            return None
        ordered_mods = [
            *(m for m in _MODAL_ORDER if m in shared_mods),
            *sorted(shared_mods - set(_MODAL_ORDER)),
        ]
        chosen_by_mod: dict[str, list[Unit]] = {}
        for m in ordered_mods:
            per_s: dict[str, list[Unit]] = {}
            for u, um in mod_units:
                if um == m:
                    per_s.setdefault(str(u.sample), []).append(u)
            chosen_by_mod[m] = [
                min(us, key=lambda u: _unit_rank(u, m)) for us in per_s.values()
            ]
        every_unit = [u for us in chosen_by_mod.values() for u in us]
        self._fetch(self._urls(every_unit), progress=show)
        per_mod: dict[str, dict[str, CountMatrix]] = {}
        for m, us in chosen_by_mod.items():
            per_mod[m] = {
                u.sample or u.label: _keep_genes(
                    self._read(u, progress=show), wanted if m == "rna" else None
                )
                for u in us
            }
        if max_cells is not None:
            rng = np.random.default_rng(seed)
            for s in list(per_mod[ordered_mods[0]]):
                obs_lists = [list(per_mod[m][s].obs.index) for m in ordered_mods]
                shared_set = set(obs_lists[0]).intersection(*obs_lists[1:])
                cells = [c for c in obs_lists[0] if c in shared_set]
                idx = _draw(len(cells), max_cells, rng)
                if idx is not None:
                    keep = [cells[i] for i in idx]
                    for m in ordered_mods:
                        cm = per_mod[m][s]
                        pos = cm.obs.index.get_indexer(keep)
                        per_mod[m][s] = dataclasses.replace(
                            cm,
                            X=cm.X[pos],
                            obs=cm.obs.iloc[pos].copy(),
                            spatial_coords=(
                                cm.spatial_coords[pos]
                                if cm.spatial_coords is not None
                                else None
                            ),
                        )
        built: dict[str, Any] = {}
        for m, cms in per_mod.items():
            built[m] = (
                next(iter(cms.values())).to_anndata()
                if len(cms) == 1
                else bind_counts(cms)
            )
        return built

    @staticmethod
    def _modal_feature_classes(
        lead: Any, wanted: set[str] | None
    ) -> dict[str, Any] | None:
        """One 10x matrix with several feature_type classes."""
        if "feature_type" not in lead.var.columns:
            return None
        mapped = (
            lead.var["feature_type"]
            .astype(str)
            .str.strip()
            .str.lower()
            .map(_FEATURE_TYPE_MODALITY)
        )
        present = [m for m in _MODAL_ORDER if (mapped == m).any()]
        if len(present) < 2:  # noqa: PLR2004
            return None
        ad = _require("anndata")
        out = {
            m: ad.AnnData(
                X=lead.X[:, (mapped == m).to_numpy()],
                obs=lead.obs.copy(),
                var=lead.var.loc[mapped == m].copy(),
            )
            for m in present
        }
        if wanted is not None and "rna" in out:
            out["rna"] = _keep_genes_adata(out["rna"], wanted)
        return out

    def _align_modal_anndatas(
        self,
        mods: dict[str, Any],
        *,
        sample: str | list[str] | None,
        max_cells: int | None,
        seed: int | None,
        fragments: bool,
        progress: bool | None,
    ) -> dict[str, Any]:
        names_lists = [list(a.obs_names) for a in mods.values()]
        shared_set = set(names_lists[0]).intersection(*names_lists[1:])
        cells = [c for c in names_lists[0] if c in shared_set]
        if cells:
            idx = _draw(len(cells), max_cells, np.random.default_rng(seed))
            if idx is not None:
                cells = [cells[i] for i in idx]
            # a modality already on these cells in this order is not copied
            mods = {
                k: a if names == cells else a[cells].copy()
                for (k, a), names in zip(mods.items(), names_lists, strict=True)
            }
        target = mods.get("atac") or next(iter(mods.values()))
        self._attach_anndata_fragments(
            target, sample, download=fragments, progress=progress
        )
        return mods

    def native(self, sample: str | None = None, *, progress: bool | None = None) -> Any:
        """Return a file-native object when the format has one, else CountMatrix."""
        unit = self._one(sample)
        show = self.progress if progress is None else progress
        if unit.fmt == "h5ad":
            return read_h5ad(self._fetch(unit.urls, progress=show)[0])
        if unit.fmt == "h5mu":
            return read_h5mu_modalities(self._fetch(unit.urls, progress=show)[0])
        return self._read(unit, progress=show)

    _SC_FMTS = frozenset({"10x_mtx", "10x_h5", "h5ad", "h5mu", "loom"})
    _BULK_FMTS = frozenset({"rcc", "dcc"})

    def _read(
        self,
        unit: Unit,
        *,
        progress: bool | None = None,
        feature_type: Any = _FROM_ASSAY,
    ) -> CountMatrix:
        if unit.fmt == "tar":
            return self._read(
                self._expand_tar(unit, progress=progress),
                progress=progress,
                feature_type=feature_type,
            )
        if feature_type is _FROM_ASSAY:
            feature_type = self.feature_type

        self._fetch(
            [*unit.urls, *(f.url for f in unit.spatial_files)], progress=progress
        )
        # Preserve fetch order when paths are assigned to URLs.
        by_role: dict[Role, Path] = {}
        for f in unit.files:
            by_role.setdefault(f.role, _unwrap_single_tar(self._path_for(f.url)))

        h5ad_spatial_coords: np.ndarray | None = None
        h5ad_spatial_uns: dict[str, Any] | None = None
        if unit.fmt == "10x_mtx" and not is_matrix_market(by_role[Role.Mtx]):
            # grouped on its name beside cell and gene files, yet a dense table
            x, obs, var = read_table(by_role[Role.Mtx])
        elif unit.fmt == "10x_mtx":
            barcodes, features = by_role[Role.Barcodes], by_role[Role.Features]
            if len(unit.files) > len(by_role):
                paths = {
                    role: [self._path_for(f.url) for f in unit.files if f.role is role]
                    for role in (Role.Barcodes, Role.Features)
                }
                barcodes, features = pick_by_length(
                    by_role[Role.Mtx], paths[Role.Barcodes], paths[Role.Features]
                )
            x, obs, var = read_10x_mtx(
                by_role[Role.Mtx], barcodes, features, feature_type=feature_type
            )
        elif unit.fmt == "10x_h5":
            x, obs, var = read_10x_h5(by_role[Role.H5], feature_type=feature_type)
        elif unit.fmt == "h5ad":
            a = read_h5ad(by_role[Role.H5ad])
            x, obs, var = a.X, a.obs, a.var
            if "spatial" in a.obsm:
                h5ad_spatial_coords = np.asarray(a.obsm["spatial"], dtype=float)
                if detect_spatial_coords(obs) is None and h5ad_spatial_coords.shape == (
                    len(obs),
                    2,
                ):
                    obs = obs.copy()
                    obs["spatial_x"] = h5ad_spatial_coords[:, 0]
                    obs["spatial_y"] = h5ad_spatial_coords[:, 1]
            if isinstance(a.uns.get("spatial"), dict):
                h5ad_spatial_uns = dict(a.uns["spatial"])
        elif unit.fmt == "h5mu":
            x, obs, var = read_h5mu(by_role[Role.H5mu], assay=self.assay)
        elif unit.fmt == "loom":
            x, obs, var = read_loom(by_role[Role.Loom])
        elif unit.fmt == "rds":
            x, obs, var = read_rds(by_role[Role.Rds], assay=self.assay)
        elif unit.fmt == "rcc":
            x, obs, var = read_rcc(by_role[Role.Rcc], label=unit.label)
        elif unit.fmt == "dcc":
            x, obs, var = read_dcc(by_role[Role.Dcc], label=unit.label)
        elif unit.fmt == "table":
            x, obs, var = read_table(by_role[Role.Table])
        else:
            msg = f"{unit.label}: no reader for format {unit.fmt!r}"
            raise ValueError(msg)

        return self._finish(unit, x, obs, var, h5ad_spatial_coords, h5ad_spatial_uns)

    def _finish(
        self,
        unit: Unit,
        x: Any,
        obs: pd.DataFrame,
        var: pd.DataFrame,
        spatial_coords: np.ndarray | None = None,
        spatial_uns: dict[str, Any] | None = None,
    ) -> CountMatrix:
        """Everything a parsed matrix gains from its unit: annotation, names, kind."""
        obs = self._merge_metadata(unit, obs)
        spatial_paths = [self._path_for(f.url) for f in unit.spatial_files]
        obs = self._merge_spatial(unit, spatial_paths, obs)
        spatial_dir = self._stage_spatial_dir(unit, spatial_paths)
        if "library" not in obs.columns:
            tags = counts_meta.library_tags(obs.index)
            if tags is not None:
                # each cell's library in a pooled matrix, read below like any column
                obs = obs.assign(library=tags.to_numpy())
        if unit.sample and unit.sample.startswith("GSM") and len(obs) == 1:
            # one-column bulk unit: name it the GSM, keep the submitter name as label
            if "label" not in obs.columns:
                obs = obs.assign(label=[str(obs.index[0])])
            obs.index = pd.Index([unit.sample])
        if self.sample_metadata:
            obs = self._attach_sample_metadata(unit, obs)
        if unit.fmt in self._SC_FMTS:
            kind, ev = "single_cell", [f"{unit.fmt} file"]
        elif unit.fmt in self._BULK_FMTS:
            kind, ev = "bulk", [f"{unit.fmt} file"]
        else:
            kind, ev = infer_kind(obs, self._n_samples)
        return CountMatrix(
            X=x,
            obs=obs,
            var=var,
            kind=kind,
            fmt=unit.fmt,
            accession=unit.sample or self.accession,
            source=", ".join(sorted(f.name for f in unit.files)),
            evidence=ev,
            metadata_fields=describe_metadata([str(c) for c in obs.columns]),
            spatial_dir=spatial_dir,
            spatial_coords=spatial_coords,
            spatial_uns=spatial_uns,
        )

    def samples(
        self, *, min_cell_count: int | None = 1, **filters: Any
    ) -> pd.DataFrame:
        """
        Return samples with readable units, after harmonised cohort filtering.

        Requires a GSE. `min_cell_count` drops samples without recorded counts
        unless None.

        Args:
            min_cell_count: Smallest cell count to keep. None keeps everything.
            **filters: Cohort filters, such as tissue="liver".

        Returns:
            Matching samples, most cells first, with `unit` and `format`.

        """
        if self.accession.startswith("E-"):
            msg = (
                f"{self.accession} attaches its files to the experiment, so no unit "
                "belongs to a sample; pick a unit by its label in manifest()"
            )
            raise ValueError(msg)
        if not self.accession.startswith("GSE"):
            msg = f"{self.accession} is a single sample; give a GSE to select within it"
            raise ValueError(msg)
        rows = self.client.sample_search(
            study_accession=self.accession, min_cell_count=min_cell_count, **filters
        ).to_df()
        if rows.empty and min_cell_count is not None:
            # bulk samples record no cell count, so the single-cell default drops them
            rows = self.client.sample_search(
                study_accession=self.accession, min_cell_count=None, **filters
            ).to_df()
            if not rows.empty:
                logger.info(
                    "no sample in %s records a cell count; ignoring min_cell_count=%s",
                    self.accession,
                    min_cell_count,
                )
        if rows.empty:
            return rows

        units = {u.sample: u for u in self.units() if u.sample}
        out = rows[rows["sample"].isin(units)].copy()
        if out.empty:
            logger.warning(
                "%d sample(s) matched the filters, but none ships a counts file; "
                "see .manifest()",
                len(rows),
            )
            return out
        out["unit"] = [units[s].label for s in out["sample"]]
        out["format"] = [units[s].fmt for s in out["sample"]]
        if "cells" in out.columns:
            out = out.sort_values("cells", ascending=False, na_position="last")
        front = [c for c in ("sample", "unit", "format", "cells", "tissue") if c in out]
        return out[front + [c for c in out.columns if c not in front]]

    @property
    def design(self) -> pd.DataFrame:
        """Sample-level characteristics fetched during file resolution."""
        if self._design is None:
            self.files()
            self._design = sample_frame(self._samples)
        return self._design

    def _attach_sample_metadata(self, unit: Unit, obs: pd.DataFrame) -> pd.DataFrame:
        """
        Carry study-level sample characteristics onto observations.

        Single-cell rows get sample values broadcast. Bulk rows join by sample
        index. Per-cell obs columns win over sample-level columns.
        """
        design = self.design
        if design.empty:
            return obs

        if unit.sample and unit.sample in design.index:
            for column, value in design.loc[unit.sample].items():
                if column not in obs.columns:
                    obs[column] = value
            obs["sample"] = unit.sample
            return obs

        shared = obs.index.intersection(design.index)
        if shared.empty:
            per_cell = self._cells_to_gsm(obs)
            if per_cell is not None:
                new = [c for c in design.columns if c not in per_cell.columns]
                return per_cell.join(design[new], on="sample")
            mapped = self._columns_to_gsm(unit, obs)
            if mapped is None:
                return obs
            obs = mapped
            shared = obs.index.intersection(design.index)
        new = [c for c in design.columns if c not in obs.columns]
        logger.info(
            "%s: attached %d sample column(s) to %d/%d observations",
            unit.label,
            len(new),
            len(shared),
            len(obs),
        )
        return obs.join(design[new], how="left")

    def _gsm_fields(self) -> pd.DataFrame:
        """Sample text a submitter id can sit in, in the order to try it."""
        design = self.design
        description = pd.Series(
            {s.accession: getattr(s, "description", None) for s in self._samples},
            name="description",
        )
        return (
            design[["title"]]
            .join(description)
            .join(design.drop(columns="title"))
            .select_dtypes(include=["object", "str"])
        )

    def _cells_to_gsm(self, obs: pd.DataFrame) -> pd.DataFrame | None:
        """
        Name each cell's GSM from a deposited per-cell sample column.

        A series-level matrix pools every sample. The submitter's annotation
        says which cell came from which, in the words of a sample's title.
        """
        fields = self._gsm_fields()
        columns = {}
        for col in obs.columns:
            if obs[col].dtype.kind != "O":
                continue
            labels = obs[col].astype("string")
            values = [str(v) for v in labels.dropna().unique()]
            # one value per cell is a cell name, which _columns_to_gsm handles
            if 0 < len(values) < len(obs):
                columns[col] = (labels, values)
        # titles first: sorted populations make "T cell" a characteristic too
        for name in fields.columns:
            for col, (labels, values) in columns.items():
                gsm = match_gsm(values, fields[[name]])
                if gsm is None:
                    continue
                logger.info(
                    "cells mapped to %d GSM(s): %r is the sample %s",
                    len(gsm),
                    col,
                    name,
                )
                # the author's own "sample" column stays, under another name
                out = obs.rename(columns={"sample": "sample_orig"})
                mapping = dict(zip(values, gsm, strict=True))
                out["sample"] = labels.map(mapping).to_numpy()
                return out
        return None

    def _columns_to_gsm(self, unit: Unit, obs: pd.DataFrame) -> pd.DataFrame | None:
        """Name series-level columns after their GSMs, or None when none map."""
        gsm = match_gsm([str(i) for i in obs.index], self._gsm_fields())
        if gsm is None:
            logger.warning(
                "%s: sample metadata not joined; no sample field names the %d "
                "column(s) one-to-one",
                unit.label,
                len(obs),
            )
            return None
        obs = obs.copy()
        if "label" not in obs.columns:
            obs["label"] = obs.index.astype(str)
        obs.index = pd.Index(gsm)
        obs["sample"] = gsm
        return obs

    def _merge_metadata(self, unit: Unit, obs: pd.DataFrame) -> pd.DataFrame:
        """
        Join sidecar annotation onto obs by cell label.

        Only rows already in obs are kept, because outer joins invent cells.
        The table that covers the most cells joins first, so a sibling library's
        table cannot claim a column through chance barcode collisions.
        """
        found = []
        for f in unit.metadata_files:
            path = self._path_for(f.url)
            try:
                if path not in self._meta_cache:
                    self._meta_cache[path] = (counts_meta.read_sidecar(path), {})
            except Exception as e:
                logger.warning("could not read metadata %s: %s", f.name, e)
                continue
            meta, forms = self._meta_cache[path]
            key, rows = counts_meta.locate(obs, meta, unit.sample, forms)
            if key is None:
                logger.info(
                    "%s: %s does not name this unit's cells, skipping",
                    unit.label,
                    f.name,
                )
                continue
            found.append((int((rows >= 0).sum()), f.name, meta, key, rows))

        for hits, name, meta, key, rows in sorted(found, key=lambda t: -t[0]):
            before = obs.shape[1]
            obs = counts_meta.attach(obs, meta, key, rows)
            logger.info(
                "%s: merged %d metadata column(s) from %s covering %d/%d cells",
                unit.label,
                obs.shape[1] - before,
                name,
                hits,
                len(obs),
            )
        return obs

    def _merge_spatial(
        self, unit: Unit, spatial_paths: list[Path], obs: pd.DataFrame
    ) -> pd.DataFrame:
        """Attach 10x SpaceRanger tissue_positions onto obs when deposited."""
        candidates = [p for p in spatial_paths if is_spatial_positions(p.name)]
        seen_paths: set[Path] = set()
        for path in candidates:
            if path in seen_paths or not path.exists():
                continue
            seen_paths.add(path)
            try:
                pos = counts_meta.read_spatial_positions(path)
            except Exception as e:
                logger.debug("could not read spatial positions %s: %s", path.name, e)
                continue
            key, rows = counts_meta.locate(obs, pos, unit.sample)
            if key is not None:
                obs = counts_meta.attach(obs, pos, key, rows)
                break
        return obs

    def _stage_spatial_dir(self, unit: Unit, spatial_paths: list[Path]) -> Path | None:
        """Stage canonical SpaceRanger files into a unit-scoped spatial directory."""
        candidates = [p for p in spatial_paths if p.exists()]
        if not candidates:
            return None
        canon = [spatial_asset_name(p.name) for p in candidates]
        raw_key = unit.sample or unit.label or self.accession
        if unit.spatial_bin is not None:
            raw_key = f"{raw_key}_{unit.spatial_bin}"
        safe_key = "".join(c if c.isalnum() or c in "._-" else "_" for c in raw_key)
        stage_dir = self._cache / f"{safe_key}.spatial"
        stage_dir.mkdir(parents=True, exist_ok=True)
        staged = 0
        for src, target_name in zip(candidates, canon, strict=True):
            if target_name is None:
                continue
            dest = stage_dir / target_name
            if not dest.exists():
                tmp = stage_dir / f".{target_name}.tmp"
                try:
                    if _compression(src) is not None:
                        with _open(src, "rb") as fin, tmp.open("wb") as fout:
                            shutil.copyfileobj(fin, fout)
                    else:
                        shutil.copyfile(src, tmp)
                    tmp.replace(dest)
                except OSError:
                    tmp.unlink(missing_ok=True)
                    continue
            staged += 1
        pq_dest = stage_dir / "tissue_positions.parquet"
        csv_dest = stage_dir / "tissue_positions.csv"
        if pq_dest.exists() and not csv_dest.exists():
            try:
                counts_meta.parquet_to_csv(pq_dest, csv_dest)
            except Exception as e:
                logger.debug("could not convert tissue_positions.parquet: %s", e)
        return stage_dir if staged > 0 else None

    def _expand_tar(self, unit: Unit, *, progress: bool | None = None) -> Unit:
        """Extract a tar's matrix members and regroup them as if they were files."""
        # urls sort annotation ahead of the archive, so ask for the archive by name
        self._fetch(unit.urls, progress=progress)
        tar_path = self._path_for(unit.files[0].url)
        dest = self._cache / f"{tar_path.name}.extracted"
        if not dest.exists():
            tmp = Path(tempfile.mkdtemp(dir=self._cache))
            try:
                # by name: is_zipfile() is true for a tar that ends in a zip
                if tar_path.suffix.lower() == ".zip":
                    _unzip_members(tar_path, tmp)
                else:
                    # r|* streams. r:* inflates a .tar.gz twice, once to enumerate
                    with tarfile.open(tar_path, mode="r|*") as tf:
                        for m in tf:
                            if m.isfile() and (
                                _wanted_member(m.name)
                                or m.name.lower().endswith(".zip")
                            ):
                                tf.extract(m, tmp, filter="data")
                for z in sorted(tmp.rglob("*.zip")):
                    _unzip_members(z, z.with_suffix(""))
                    z.unlink()
                if not any(p.is_file() for p in tmp.rglob("*")):
                    # an empty directory would pass for the cache of the archive
                    msg = f"{tar_path.name}: no readable matrix inside"
                    raise ValueError(msg)
                tmp.rename(dest)
            finally:
                # clears a failed extraction; a no-op after the rename
                shutil.rmtree(tmp, ignore_errors=True)

        files = []
        for p in sorted(dest.rglob("*")):
            if not p.is_file() or not _wanted_member(p.name):
                continue
            member = p.relative_to(dest).as_posix()
            files.append(
                SuppFile(
                    url=p.as_uri(),
                    role=classify(p.name),
                    # a zip member has its GSM in the directory of the zip
                    sample=gsm_in(p.name) or gsm_in(member),
                    member=member,
                )
            )
        units = group(files, self.accession, self.assay)
        if not units:
            msg = f"{tar_path.name}: no readable matrix inside"
            raise ValueError(msg)
        units = [u for u in units if u.preferred] or units
        if len(units) > 1:
            logger.info(
                "%s holds %d units; reading the first (%s). Extracted to %s",
                tar_path.name,
                len(units),
                units[0].label,
                dest,
            )
        inner = units[0]
        # members rarely repeat the GSM, and series-level annotation sits outside
        inner.sample = inner.sample or unit.sample
        inner.platform = inner.platform or unit.platform
        have = {f.url for f in inner.metadata_files}
        inner.metadata_files += [f for f in unit.metadata_files if f.url not in have]
        # every asset in the archive belongs to the unit read from it
        inner.spatial_files = spatial_for(
            inner, [*unit.spatial_files, *(f for f in files if f.role is Role.Skip)]
        )
        return inner


def _wanted_member(name: str) -> bool:
    """Whether an archive member is a matrix file or a spatial asset."""
    return classify(name) is not Role.Skip or is_spatial_asset(name)


def _unzip_members(path: Path, out: Path) -> None:
    """Extract the matrix files and spatial assets of a zip into a directory."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = [
                i.filename
                for i in zf.infolist()
                if not i.is_dir() and _wanted_member(i.filename)
            ]
            # ZipFile.extract() strips absolute paths and ".." from a member name
            zf.extractall(out, members=names)  # noqa: S202
    except zipfile.BadZipFile as e:
        logger.warning("could not unzip %s: %s", path.name, e)


# the name the R client uses. Nothing is fetched before .matrix()
SeqoutListCounts = SeqoutCounts
seqout_counts = SeqoutCounts
seqout_list_counts = SeqoutCounts


# Store large zero-padded unions sparsely to bound memory use.
_DENSE_ELEMENT_LIMIT = 50_000_000


def _densify_would_blow_up(adatas: list[Any], n_features: int, n_cells: int) -> bool:
    """Whether an outer join has to go sparse to fit."""
    if all(hasattr(a.X, "nnz") for a in adatas):
        return False
    if all(a.n_vars == n_features for a in adatas):
        return False
    return n_features * n_cells > _DENSE_ELEMENT_LIMIT


def _check_features(
    keys: list[str],
    features: list[set[str]],
    shared: set[str],
    *,
    strict: bool,
) -> None:
    """Warn, or raise, when an inner join drops features."""
    dropped = {k: len(f) - len(shared) for k, f in zip(keys, features, strict=True)}
    if not any(dropped.values()):
        return
    worst = sorted(dropped.items(), key=lambda kv: -kv[1])[:3]
    detail = ", ".join(f"{k} loses {n}" for k, n in worst if n)
    msg = (
        f"the {len(keys)} matrices do not share a feature space: "
        f"{len(shared)} features are common to all, and binding on them drops "
        f"up to {max(dropped.values())} per matrix ({detail})"
    )
    if strict:
        raise ValueError(msg)
    logger.warning("%s. Pass strict=True to make this an error.", msg)


def _wanted_genes(genes: Iterable[str] | None) -> set[str] | None:
    """Return the requested gene names as strings, None when none were asked for."""
    return None if genes is None else {str(g) for g in genes}


def _gene_mask(var: pd.DataFrame, wanted: set[str]) -> np.ndarray:
    """Rows of var that wanted names, by index or by any text column."""
    hit = np.asarray(var.index.astype(str).isin(wanted))
    for col in var.columns:
        # the symbol often sits in a column while the index holds Ensembl ids
        if var[col].dtype.kind not in "biuf":
            hit |= var[col].astype(str).isin(wanted).to_numpy()
    if not hit.any():
        msg = "none of the requested genes is in the matrix"
        raise ValueError(msg)
    return hit


def _keep_genes(cm: CountMatrix, wanted: set[str] | None) -> CountMatrix:
    """Features that `wanted` names, by name or by any text column of var."""
    if wanted is None:
        return cm
    hit = _gene_mask(cm.var, wanted)
    return dataclasses.replace(cm, X=cm.X[:, hit], var=cm.var[hit].copy())


def _keep_genes_adata(adata: Any, wanted: set[str]) -> Any:
    """Subset an AnnData by `var_names` or any text `var` column."""
    return adata[:, _gene_mask(adata.var, wanted)].copy()


def pool_counts(
    accessions: Iterable[str],
    *,
    genes: Iterable[str] | None = None,
    gene_names: bool = True,
    max_cells: int | None = None,
    seed: int | None = None,
    join: Literal["inner", "outer"] = "inner",
    cache_dir: Path | str | None = None,
    **kwargs: Any,
) -> Any:
    """
    Read several studies into one AnnData.

    Each accession is read as `SeqoutListCounts(accession).anndata()` and the
    results are bound on the features they share. `obs["dataset"]` names the
    study of each cell and `obs["sample"]` keeps the study's own sample.

    Nothing is harmonised. Studies that name genes differently (Ensembl ids
    in one, symbols in another) share no feature and the bind raises. Label
    columns keep the names their authors gave them.

    Args:
        accessions: GEO, ArrayExpress or GEA accessions.
        genes: Keep only these features in every study.
        gene_names: Name the features by the gene names in the files. The
            studies bind on their identifiers first, because a name can stand
            for two genes.
        max_cells: Cap on cells kept per unit, sampled at random.
        seed: Seed for that draw.
        join: "inner" for the shared features, "outer" for the union.
        cache_dir: Download cache. Each study takes its own directory below
            it, because two studies often ship a file of the same name.
        **kwargs: Passed to `SeqoutListCounts`, e.g. `client`.

    Returns:
        One AnnData, cells by genes.

    """
    if isinstance(accessions, str):
        accessions = [accessions]
    # the first study empties a generator
    genes = None if genes is None else list(genes)
    parts: dict[str, Any] = {}
    for a in dict.fromkeys(accessions):
        counts = SeqoutCounts(
            a,
            cache_dir=Path(cache_dir) / a if cache_dir is not None else None,
            **kwargs,
        )
        try:
            # bind on identifiers; a name can stand for two genes
            parts[a] = counts.anndata(
                genes=genes, gene_names=False, max_cells=max_cells, seed=seed
            )
        finally:
            close = getattr(counts, "close", None)
            if callable(close):
                close()
    out = bind_counts(parts, join=join)
    out.obs["dataset"] = out.obs["sample"]
    # the bind wrote its own "sample". Put the study's back
    out.obs["sample"] = np.concatenate(
        [
            a.obs["sample"].to_numpy(dtype=object)
            if "sample" in a.obs
            else np.full(a.n_obs, None, dtype=object)
            for a in parts.values()
        ]
    )
    if gene_names:
        _use_gene_names(out)
    return out


_GENE_NAME_COLS = ("gene_name", "symbol", "gene_names")
_ENSEMBL_GENE_RE = re.compile(r"^ENS[A-Z]*G\d+")


def _gene_name_column(var: pd.DataFrame) -> str | None:
    """First gene-name column in ``var``, matching case-insensitively."""
    by_lower = {str(c).lower(): c for c in var.columns}
    for want in _GENE_NAME_COLS:
        if want in by_lower:
            return by_lower[want]
    return None


def _looks_like_ensembl(names: Any) -> bool:
    """Whether more than half of ``names`` are Ensembl gene identifiers."""
    items = [str(x) for x in names]
    if not items:
        return False
    hits = sum(bool(_ENSEMBL_GENE_RE.match(x)) for x in items)
    return hits / len(items) > 0.5  # noqa: PLR2004


def _use_gene_names(adata: Any) -> None:
    """Index the features by the gene names that the files give."""
    col = _gene_name_column(adata.var)
    if col is None:
        return
    # other name columns replace only Ensembl IDs; tables may already hold symbols
    if str(col).lower() != "gene_name" and not _looks_like_ensembl(adata.var_names):
        return
    raw = adata.var[col]
    valid = raw.notna() & (raw.astype(str).str.strip() != "")
    if not valid.any():
        return
    if "gene_id" not in adata.var.columns:
        adata.var["gene_id"] = adata.var_names.astype(str)
    names = raw.astype(str)
    # a Series would give the index the name of the column
    adata.var_names = names.where(valid, adata.var_names).to_numpy()
    adata.var_names_make_unique()


def bind_counts(
    matrices: dict[str, Any] | list[Any],
    labels: list[str] | None = None,
    max_cells: int | None = None,
    seed: int | None = None,
    *,
    strict: bool = False,
    join: Literal["inner", "outer"] = "inner",
) -> Any:
    """
    Bind counts matrices across samples.

    join="inner" keeps shared genes and warns when features are dropped.
    Per-sample peak calls can have different feature sets. strict=True raises
    on feature loss.

    join="outer" keeps the union and fills absent genes with zero. A zero there
    means "not in this matrix", not "measured as zero".

    Dense and sparse inputs can be mixed. Dense outer joins above 5e7
    elements use sparse storage to bound memory when features barely overlap.

    Args:
        matrices: CountMatrix objects, as SeqoutListCounts.matrices() returns.
        labels: One name per matrix, used for the `sample` column and the cell
            name suffix. Defaults to the dict keys.
        max_cells: Cap on cells kept per matrix, sampled at random. None keeps
            all. Pass seed for a reproducible draw.
        seed: Seed for that draw.
        strict: Raise rather than warn when the feature sets differ. Ignored
            for join="outer", which drops nothing.
        join: "inner" for the shared genes, "outer" for the union zero-filled.

    Returns:
        One AnnData, cells by genes.

    """
    if join not in ("inner", "outer"):
        msg = f"join must be 'inner' or 'outer', not {join!r}"
        raise ValueError(msg)
    items = (
        list(matrices.items())
        if isinstance(matrices, dict)
        else [(str(i), m) for i, m in enumerate(matrices)]
    )
    if not items:
        msg = "matrices is empty"
        raise ValueError(msg)
    keys = [str(k) for k, _ in items] if labels is None else [str(x) for x in labels]
    if len(keys) != len(items):
        msg = f"labels has {len(keys)} entries, matrices has {len(items)}"
        raise ValueError(msg)

    ad = _require("anndata")
    rng = np.random.default_rng(seed)
    adatas = []
    for _, m in items:
        a = m.to_anndata() if isinstance(m, CountMatrix) else m
        idx = _draw(a.n_obs, max_cells, rng)
        if idx is not None:
            a = a[idx].copy()
        adatas.append(a)

    # to_anndata() normalised both input shapes, so var_names is the one
    # place the feature sets live from here on
    features = [set(a.var_names) for a in adatas]
    if join == "inner":
        shared = features[0].intersection(*features[1:])
        if not shared:
            msg = (
                f"the {len(items)} matrices share no features; "
                f'pass join="outer" to keep the union instead'
            )
            raise ValueError(msg)
        _check_features(keys, features, shared, strict=strict)
    else:
        n_features = len(set().union(*features))
        n_cells = sum(a.n_obs for a in adatas)
        if _densify_would_blow_up(adatas, n_features, n_cells):
            sparse = _require("scipy.sparse")
            logger.info(
                "binding %d features x %d cells as a sparse matrix; dense would "
                "allocate %d elements, nearly all of them zero",
                n_features,
                n_cells,
                n_features * n_cells,
            )
            # Copy before conversion to preserve the caller's AnnData.
            adatas = [
                a
                if hasattr(a.X, "nnz")
                else ad.AnnData(X=sparse.csr_matrix(a.X), obs=a.obs, var=a.var)
                for a in adatas
            ]

    # samples share barcodes, so names are made unique before concat
    named = []
    for a, k in zip(adatas, keys, strict=True):
        obs_names = [n if n == k else f"{n}-{k}" for n in a.obs_names]
        obs = a.obs.copy()
        obs.index = pd.Index(obs_names, name=a.obs.index.name)
        named.append(
            ad.AnnData(
                X=a.X,
                obs=obs,
                var=a.var,
                obsm=dict(a.obsm),
                layers=dict(a.layers),
                uns=a.uns,
            )
        )
    out = ad.concat(
        named,
        keys=keys,
        join=join,
        fill_value=0,
        label="sample",
        index_unique=None,
        # concat drops var, and the gene names, without it
        merge="first",
    )
    if join == "outer" and len(named) > 1:
        # merge="first" leaves var columns blank for features only in later units
        all_cols = list(dict.fromkeys(c for a in named for c in a.var.columns))
        for col in all_cols:
            series: pd.Series | None = None
            for a in named:
                if col not in a.var.columns:
                    continue
                part = a.var[col]
                if isinstance(part.dtype, pd.CategoricalDtype):
                    part = part.astype(object)
                part = part.reindex(out.var_names)
                series = part if series is None else series.combine_first(part)
            if series is not None:
                out.var[col] = series
    spatial_slices: dict[str, Any] = {}
    for a, k in zip(adatas, keys, strict=True):
        for lib_id, val in a.uns.get("spatial", {}).items():
            spatial_slices[lib_id if lib_id not in spatial_slices else k] = val
    if spatial_slices:
        out.uns["spatial"] = spatial_slices
    return out
