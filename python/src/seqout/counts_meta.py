"""
Join deposited per-cell annotation tables onto a unit's observations.

Mirrors `R/R/counts_metadata.R`: the same key detection, barcode spellings
and acceptance threshold.
"""

from __future__ import annotations

import csv
import importlib
import logging
import math
import re
import warnings
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

from seqout.counts_io import _gunzip_beside, _open
from seqout.counts_names import CELL_ID_HEADERS, LONG_ID_RE, bare_name

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

logger = logging.getLogger(__name__)

_SNIFF_LINES = 20
_SNIFF_BYTES = 1 << 16
_GSM_PREFIX = r"^GSM\d+[_-]"
_GEM_SUFFIX = r"-\d+$"
_DCC_SUFFIX = re.compile(r"\.dcc$", re.IGNORECASE)
_COSMX_SLIDE_PREFIX = r"^c_\d+_"
_COORD_NAME_RE = re.compile(r"coord|location|position|spatial")
# a cell barcode: 10x has 16 bases, Drop-seq and inDrop 12 or more
_BARCODE = r"([ACGTN]{12,})"
_TAGGED = rf"^(.*?){_BARCODE}(.*)$"
# unrelated 10x libraries share about 1% of their barcodes by chance
_MIN_COVERAGE = 0.05


def _uniform_width(lines: list[str], delim: str) -> int:
    widths = {len(row) for row in csv.reader(lines, delimiter=delim)}
    return widths.pop() if len(widths) == 1 else 0


def _sniff(lines: list[str]) -> str | None:
    """
    Delimiter that splits every line into the same number of fields.

    A character count lets the spaces in "CD14 Mono" outvote the tabs
    of a two-column table. None means whitespace.
    """
    for block in (lines[1:], lines[:1]):
        if not block:
            continue
        delim = max(("\t", ",", ";"), key=lambda d: _uniform_width(block, d))
        if _uniform_width(block, delim) > 1:
            return delim
    return None


def _read_r_frame(path: Path) -> pd.DataFrame:
    rdata = importlib.import_module("rdata")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        obj = rdata.conversion.convert(rdata.parser.parse_file(_gunzip_beside(path)))
    if isinstance(obj, dict):
        # a workspace can hold several tables. The per-cell one is the longest
        frames = [v for v in obj.values() if isinstance(v, pd.DataFrame)]
        obj = max(frames, key=len) if frames else obj
    if not isinstance(obj, pd.DataFrame):
        # a Seurat or SingleCellExperiment object deposited as the annotation
        rds = importlib.import_module("seqout.counts_rds")
        obj = rds._find_metadata(obj, None, rds._OBS_META_TOKENS)  # noqa: SLF001
    if not isinstance(obj, pd.DataFrame):
        msg = f"{path.name} holds no data frame"
        raise TypeError(msg)
    return obj


def _read_parquet_frame(path: Path) -> pd.DataFrame:
    duckdb = importlib.import_module("duckdb")
    plain = _gunzip_beside(path)
    with duckdb.connect(":memory:") as con:
        return con.execute("SELECT * FROM read_parquet(?)", [str(plain)]).df()


def parquet_to_csv(src: Path, dst: Path) -> Path:
    """Convert a SpaceRanger Parquet table to CSV via DuckDB."""
    duckdb = importlib.import_module("duckdb")
    with duckdb.connect(":memory:") as con:
        # DuckDB writes the CSV directly
        con.read_parquet(str(_gunzip_beside(src))).write_csv(str(dst), header=True)
    return dst


def _augment_cosmx_sidecar(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.shape[1] < 2:  # noqa: PLR2004
        return frame
    by_low = {str(c).strip().lower(): c for c in frame.columns}
    fov_col = by_low.get("fov")
    cid_col = by_low.get("cell_id") or by_low.get("cellid")
    if fov_col is not None and cid_col is not None:
        frame = frame.copy()
        frame[".seqout_fov_cell"] = (
            frame[fov_col].astype(str) + "_" + frame[cid_col].astype(str)
        )
    return frame


def read_sidecar(path: Path) -> pd.DataFrame:
    """
    Read an annotation table with its row labels kept as an ordinary column.

    The matrix decides which column holds the cell barcode.
    """
    low = path.name.lower()
    stem = bare_name(path.name)
    if stem.endswith(".parquet"):
        frame = _read_parquet_frame(path)
    elif stem.endswith((".rds", ".rda", ".rdata")):
        frame = _read_r_frame(path)
    else:
        with _open(path, "rb") as fh:
            # not every submitter writes UTF-8. A bad byte must not stop the sniff
            head = fh.read(_SNIFF_BYTES).decode("utf-8", errors="replace")
        raw_lines = head.splitlines()
        # BD Rhapsody opens with "##" run lines. Blank lines count toward the banner
        banner = 0
        for line in raw_lines:
            if not line.strip() or line.startswith("##"):
                banner += 1
            else:
                break
        lines = [line for line in raw_lines[banner:] if line.strip()]
        if len(head) >= _SNIFF_BYTES:
            lines = lines[:-1]  # the read stopped mid-line
        delim = _sniff(lines[:_SNIFF_LINES])
        row0 = lines[0].split(delim) if lines else [""]
        row1 = lines[1].split(delim) if len(lines) > 1 else [""]
        # a first line that opens with a barcode is a cell, not a header
        bare = bool(lines) and bool(re.search(_BARCODE, row0[0]))
        first_data = (row0[0] if bare else row1[0]).strip().strip('"')
        # a float rounds MERSCOPE EntityIDs and drops the zeros at the start
        col_dtype: dict[int, type[str]] | None = (
            {0: str} if LONG_ID_RE.match(first_data) else None
        )
        with _open(path, "rb") as fh:
            frame = pd.read_csv(
                fh,
                sep=delim or r"\s+",
                header=None if bare else "infer",
                skiprows=banner,
                dtype=col_dtype,
                # round_trip: pandas' default float parser is off by up to 1 ULP
                float_precision="round_trip",
                encoding_errors="replace",
                low_memory=False,
                # "None" and "N/A" are labels submitters use. Only NA is missing
                keep_default_na=False,
                na_values=["NA", ""],
            )
        if bare:
            if (
                frame.shape[1] == 3  # noqa: PLR2004
                and pd.api.types.is_numeric_dtype(frame.iloc[:, 1])
                and pd.api.types.is_numeric_dtype(frame.iloc[:, 2])
                and _COORD_NAME_RE.search(low)
            ):
                frame.columns = ["barcode", "x", "y"]
            else:
                # R's names for unnamed columns, so both clients attach the same ones
                frame.columns = [f"V{i + 1}" for i in range(frame.shape[1])]
    # write.table leaves the header one field short. Pandas makes that an index
    if not isinstance(frame.index, pd.RangeIndex):
        idx_name = "row.names"
        while idx_name in frame.columns:
            idx_name = f"_{idx_name}"
        frame = frame.reset_index(names=idx_name)
    frame = frame.set_axis([str(c) for c in frame.columns], axis=1)
    return _augment_cosmx_sidecar(frame)


def _key_lookup(keys: pd.Index) -> pd.Series:
    """Row of each key that occurs once, indexed by the key."""
    unique = ~keys.duplicated(keep=False)
    return pd.Series(np.flatnonzero(unique), index=keys[unique])


def _positions(
    keys: pd.Index, cells: pd.Index, lookup: pd.Series | None = None
) -> np.ndarray:
    """
    Row of each cell in `keys`, -1 when absent.

    A label that repeats on either side names more than one cell, so it
    matches nothing.
    """
    if lookup is None:
        lookup = _key_lookup(keys)
    found = np.array(lookup.reindex(cells).fillna(-1), dtype=np.int64)
    found[cells.duplicated(keep=False)] = -1
    return found


class KeyForms:
    """
    One key column of a table, with each spelling of it built on first use.

    A series-level table is offered to every unit. Only the cell side of a
    comparison changes between units, so the key side is kept.
    """

    def __init__(self, keys: pd.Series | pd.Index) -> None:
        self._raw = keys
        self._memo: dict[str, Any] = {}

    def get(self, name: str, make: Callable[[], Any]) -> Any:
        """Return what `make` builds. `make` runs once."""
        if name not in self._memo:
            self._memo[name] = make()
        return self._memo[name]

    @property
    def given(self) -> pd.Index:
        """The keys as text, as the table spells them."""
        return self.get("given", lambda: pd.Index(pd.Index(self._raw).astype(str)))

    @property
    def n_unique(self) -> int:
        """How many keys occur once, and so can name a cell."""
        return self.get(
            "n_unique", lambda: int((~self._raw.duplicated(keep=False)).sum())
        )

    def lookup(self, name: str, keys: pd.Index) -> pd.Series:
        """Return the lookup of the spelling called `name`."""
        return self.get(f"lookup:{name}", lambda: _key_lookup(keys))


def _spellings(
    cells: pd.Index, forms: KeyForms, sample: str | None
) -> Iterator[tuple[pd.Index, pd.Index, str | None]]:
    """
    Yield the ways a submitter writes one barcode on the two sides, exact first.

    The third item names the key spelling, None when it depends on the cells.
    """
    keys = forms.given
    yield cells, keys, "given"
    if sample:
        for cell_form in (
            f"{sample}_" + cells,
            f"{sample}-" + cells,
            cells + f"_{sample}",
            cells + f"-{sample}",
        ):
            yield cell_form, keys, "given"
    bare = forms.get("bare", lambda: keys.str.replace(_GSM_PREFIX, "", regex=True))
    if not bare.equals(keys):
        yield cells, bare, "bare"
    # some pipelines drop CellRanger's -1 suffix and others keep it
    yield (
        cells.str.replace(_GEM_SUFFIX, "", regex=True),
        forms.get("gem", lambda: bare.str.replace(_GEM_SUFFIX, "", regex=True)),
        "gem",
    )
    # R's make.names() turns the "-1" of a matrix header into ".1"
    if cells.str.contains(".", regex=False).any() != forms.get(
        "has_dot", lambda: keys.str.contains(".", regex=False).any()
    ):
        yield (
            cells.str.replace(".", "-", regex=False),
            forms.get("dash", lambda: keys.str.replace(".", "-", regex=False)),
            "dash",
        )
    # NanoString GeoMx DSP sidecars often append ".dcc" to ROI scan IDs
    if cells.str.contains(_DCC_SUFFIX).any() != forms.get(
        "has_dcc", lambda: keys.str.contains(_DCC_SUFFIX).any()
    ):
        yield (
            cells.str.replace(_DCC_SUFFIX, "", regex=True),
            forms.get("dcc", lambda: keys.str.replace(_DCC_SUFFIX, "", regex=True)),
            "dcc",
        )
    # NanoString CosMx AtoMx metadata prefixes "<fov>_<cell_ID>" with "c_<slide>_"
    cosmx_cells = cells.str.replace(_COSMX_SLIDE_PREFIX, "", regex=True)
    cosmx_keys = forms.get(
        "cosmx", lambda: keys.str.replace(_COSMX_SLIDE_PREFIX, "", regex=True)
    )
    if not cosmx_cells.equals(cells) or not cosmx_keys.equals(keys):
        yield cosmx_cells, cosmx_keys, "cosmx"
    tagged = _by_library_tag(cells, forms)
    if tagged is not None:
        yield tagged


def _by_library_tag(
    cells: pd.Index, forms: KeyForms
) -> tuple[pd.Index, pd.Index, str | None] | None:
    """
    Compare the bare barcode, for a table that wraps it in a library tag.

    An integrated object names its cells "HC1_AAAC...-1" or "AAAC...-1_3"
    where one library's matrix has "AAAC...-1". When the same barcode sits
    under two tags the tags are libraries, and only the tag that names the most
    of these cells is compared: the rows of another library match by
    chance.
    """
    parts = forms.get("tagged", lambda: forms.given.str.extract(_TAGGED))
    core = parts[1]
    if core.isna().all():
        return None
    cell_core = cells.str.extract(_BARCODE)[0]
    name: str | None = "core"
    if forms.get("core_repeats", lambda: bool(core.dropna().duplicated().any())):
        tag = forms.get("tag", lambda: parts[0] + "\r" + parts[2])
        ours = tag[core.isin(cell_core.dropna())]
        if ours.empty:
            return None
        # value_counts keeps first-seen order among equals, as R's table() does
        core = core.where(tag == ours.value_counts(sort=False).idxmax())
        name = None
    # neither placeholder is a barcode, so neither side matches through one
    return pd.Index(cell_core.fillna("\r")), pd.Index(core.fillna("\r\r")), name


def library_tags(cells: pd.Index) -> pd.Series | None:
    """
    Read the tag a pooled matrix puts around each barcode, when it has several.

    One matrix for a whole series names its cells "OP10_AAAC...-1" or
    "AAAC...-1_3": the tag is the only record of which library a cell is
    from. None unless every cell has one and the tags group the cells.
    """
    parts = pd.Index(cells.astype(str)).str.extract(_TAGGED)
    prefix = parts[0].str.rstrip("_-.:")
    # past the GEM well CellRanger appends
    suffix = parts[2].str.replace(r"^-\d+", "", regex=True).str.strip("_-.:")
    for tags in (prefix, suffix):
        named = tags.notna().all() and tags.ne("").all()
        if named and 1 < tags.nunique() <= len(tags) // 2:
            return tags
    return None


def match_cells(
    cells: pd.Index, keys: pd.Series | pd.Index | KeyForms, sample: str | None = None
) -> np.ndarray:
    """
    Row of each cell in `keys`, under the strictest spelling that fits.

    Spellings run from exact to loose. In an aggregated table a few of
    library 2's barcodes occur by chance as library 1's, and with the GSM
    prefix stripped another sample's rows match too. The strictest spelling
    that reaches half of the best one's matches wins.
    """
    cells = pd.Index(cells.astype(str))
    forms = keys if isinstance(keys, KeyForms) else KeyForms(keys)
    tried = []
    for cell_form, key_form, name in _spellings(cells, forms, sample):
        found = _positions(
            key_form, cell_form, forms.lookup(name, key_form) if name else None
        )
        tried.append((int((found >= 0).sum()), found))
        if tried[-1][0] == len(cells):
            break
    most = max(n for n, _ in tried)
    return next(found for n, found in tried if 2 * n >= most)


def locate(
    obs: pd.DataFrame,
    frame: pd.DataFrame,
    sample: str | None = None,
    forms: dict[str, KeyForms] | None = None,
) -> tuple[str | None, np.ndarray]:
    """
    Find the column of `frame` that names the cells of `obs`.

    Returns the column and each cell's row in `frame`. The column is None
    when no column covers enough cells to be this unit's annotation. `forms`
    keeps the key columns' spellings between calls on the same `frame`.
    """
    forms = {} if forms is None else forms
    best: str | None = None
    rows = np.full(len(obs), -1, dtype=np.int64)
    hits = 0
    needed = max(1, math.ceil(_MIN_COVERAGE * min(len(obs), len(frame))))
    for col in frame.columns:
        keys = frame[col]
        # numeric columns join on row numbers, bar explicit cell/entity ID headers
        if not isinstance(keys, pd.Series) or (
            keys.dtype.kind not in ("O", "U", "S")
            and not isinstance(keys.dtype, pd.StringDtype)
            and col.lower() not in CELL_ID_HEADERS
        ):
            continue
        # a cell type column repeats its values, and a repeated value names no cell
        column = forms.setdefault(col, KeyForms(keys))
        if column.n_unique < needed:
            continue
        found = match_cells(obs.index, column, sample)
        n = int((found >= 0).sum())
        if n > hits:
            best, rows, hits = col, found, n
        if hits == len(obs):
            break
    if hits < needed:
        return None, rows
    return best, rows


def attach(
    obs: pd.DataFrame, frame: pd.DataFrame, key: str, rows: np.ndarray
) -> pd.DataFrame:
    """
    Append the columns of `frame` that `obs` lacks, aligned by `rows`.

    A left join: cells the table does not name get missing values, and rows
    that name no cell are dropped.
    """
    new = [
        c
        for c in frame.columns
        # pandas' name for a headerless column, usually R's row numbers
        if c != key
        and c not in obs.columns
        and not c.startswith("Unnamed: ")
        and not c.startswith(".seqout_")
    ]
    if not new:
        return obs
    taken = frame[new].reset_index(drop=True).reindex(rows).set_axis(obs.index)
    return pd.concat([obs, taken], axis=1)


_SPATIAL_COLS = (
    "barcode",
    "in_tissue",
    "array_row",
    "array_col",
    "pxl_row_in_fullres",
    "pxl_col_in_fullres",
)


def read_spatial_positions(path: Path) -> pd.DataFrame:
    """
    Read a 10x SpaceRanger tissue_positions file (v1 CSV, v2 CSV, or HD Parquet).

    Returns a DataFrame with `barcode` and the five coordinate/tissue columns.
    """
    if bare_name(path.name).endswith(".parquet"):
        frame = _read_parquet_frame(path)
        return frame.set_axis([str(c) for c in frame.columns], axis=1)
    with _open(path) as fh:
        first = fh.readline().strip()
    headerless = bool(first) and not first.lower().startswith("barcode")
    with _open(path, "rb") as fh:
        frame = pd.read_csv(
            fh,
            header=None if headerless else 0,
            names=list(_SPATIAL_COLS) if headerless else None,
            low_memory=False,
        )
    return frame.set_axis([str(c) for c in frame.columns], axis=1)
