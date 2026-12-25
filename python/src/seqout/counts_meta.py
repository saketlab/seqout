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
    from collections.abc import Callable, Iterable, Iterator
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
_BARCODE_ANY = r"[ACGTN]{12,}"
_TAGGED = rf"^(.*?){_BARCODE}(.*)$"
# unrelated 10x libraries share about 1% of their barcodes by chance
_MIN_COVERAGE = 0.05
_SCOPED_IMPLICIT_MIN_COV = 0.5
_SCOPED_IMPLICIT_MIN_ROWS = 5
_SCOPED_DOMINANT_FRAC = 0.9

_SIDECAR_SAMPLE_COLS = frozenset(
    {
        "sample",
        "sample_id",
        "sampleid",
        "sample_name",
        "samplename",
        "specimen",
        "specimen_id",
        "patient",
        "patient_id",
        "donor",
        "donor_id",
        "subject",
        "subject_id",
        "library",
        "library_id",
        "batch",
        "batch_id",
        "orig.ident",
        "orig_ident",
        "dataset",
        "gsm",
        "accession",
        "id",
        "name",
        "row.names",
    }
)


def _clean_unit_ids(sample: str | Iterable[str] | None) -> list[str]:
    if sample is None:
        return []
    raw = [sample] if isinstance(sample, str) else list(sample)
    out: list[str] = []
    seen: set[str] = set()
    for s in raw:
        if s is None or (not isinstance(s, str) and pd.isna(s)):
            continue
        txt = str(s).strip()
        if txt and txt not in seen:
            out.append(txt)
            seen.add(txt)
    return out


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
        # BD Rhapsody opens with "##" run lines; blank lines count as banner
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
    cells: pd.Index, forms: KeyForms, sample: str | Iterable[str] | None
) -> Iterator[tuple[pd.Index, pd.Index, str | None]]:
    """
    Yield the ways a submitter writes one barcode on the two sides, exact first.

    The third item names the key spelling, None when it depends on the cells.
    """
    keys = forms.given
    yield cells, keys, "given"
    for sid in _clean_unit_ids(sample):
        for cell_form in (
            f"{sid}_" + cells,
            f"{sid}-" + cells,
            cells + f"_{sid}",
            cells + f"-{sid}",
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


def _barcode_sides(parts: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    """Tags before and after each barcode, from a _TAGGED extract."""
    # past the GEM well CellRanger appends
    suffix = parts[2].str.replace(r"^-\d+", "", regex=True).str.strip("_-.:")
    return parts[0].str.rstrip("_-.:"), suffix


def library_tags(cells: pd.Index) -> pd.Series | None:
    """
    Read the tag a pooled matrix puts around each barcode, when it has several.

    One matrix for a whole series names its cells "OP10_AAAC...-1" or
    "AAAC...-1_3": the tag is the only record of which library a cell is
    from. None unless every cell has one and the tags group the cells.
    """
    parts = pd.Index(cells.astype(str)).str.extract(_TAGGED)
    for tags in _barcode_sides(parts):
        named = tags.notna().all() and tags.ne("").all()
        if named and 1 < tags.nunique() <= len(tags) // 2:
            return tags
    return None


def match_cells(
    cells: pd.Index,
    keys: pd.Series | pd.Index | KeyForms,
    sample: str | Iterable[str] | None = None,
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


def _key_library_tags(forms: KeyForms) -> pd.Series:
    r"""Return non-empty library tags (prefix\rsuffix) around barcodes in keys."""

    def make() -> pd.Series:
        parts = forms.get("tagged", lambda: forms.given.str.extract(_TAGGED))
        pref, suff = (s.fillna("") for s in _barcode_sides(parts))
        has_tag = parts[1].notna() & (pref.ne("") | suff.ne(""))
        tags = pd.Series(pd.NA, index=parts.index, dtype="object")
        tags.loc[has_tag] = (pref[has_tag] + "\r" + suff[has_tag]).to_numpy()
        return tags

    return forms.get("key_tags", make)


def _passes_scoped_coverage(  # noqa: PLR0911
    cells: pd.Index,
    forms: KeyForms,
    rows: np.ndarray,
    hits: int,
    unit_ids: list[str],
) -> bool:
    """
    Whether the matched rows cover enough of the unit or library tag.

    An unfiltered droplet matrix joins its few annotated cells in a multi-sample
    table. A chance overlap with a sibling library stays below the threshold.
    """
    if hits <= 0:
        return False
    tags = _key_library_tags(forms)
    matched_idx = rows[rows >= 0]
    matched_tags = tags.iloc[matched_idx].dropna()
    if len(matched_tags) < _SCOPED_DOMINANT_FRAC * hits:
        return False
    counts = matched_tags.value_counts(sort=False)
    dom_tag = str(counts.idxmax())
    n_dom_matched = int(counts.max())
    n_tag_total = int((tags == dom_tag).sum())
    if n_tag_total <= 0 or n_tag_total >= len(forms.given):
        return False

    dom_pref, _, dom_suff = dom_tag.partition("\r")
    dom_pref_low, dom_suff_low = dom_pref.lower(), dom_suff.lower()
    want = {u.lower() for u in unit_ids}
    explicit_id = (bool(dom_pref_low) and dom_pref_low in want) or (
        bool(dom_suff_low) and dom_suff_low in want
    )

    cell_tags_match = False
    if not explicit_id:
        matched_cells = pd.Index(cells[rows >= 0][:200].astype(str))
        if len(matched_cells) > 0:
            cparts = matched_cells.str.extract(_TAGGED)
            c_has = cparts[1].notna()
            if float(c_has.mean()) >= _SCOPED_DOMINANT_FRAC:
                cpref, csuff = _barcode_sides(cparts[c_has].fillna(""))
                target_tag = f"{dom_pref_low}\r{dom_suff_low}"
                cell_tags_match = (
                    float(((cpref + "\r" + csuff).str.lower() == target_tag).mean())
                    >= _SCOPED_DOMINANT_FRAC
                )

    if explicit_id or cell_tags_match:
        needed_scoped = max(1, math.ceil(_MIN_COVERAGE * min(len(cells), n_tag_total)))
        return n_dom_matched >= needed_scoped

    cov = n_dom_matched / n_tag_total
    if (
        len(cells) <= n_tag_total
        or n_tag_total < _SCOPED_IMPLICIT_MIN_ROWS
        or cov < _SCOPED_IMPLICIT_MIN_COV
    ):
        return False
    parts = forms.get("tagged", lambda: forms.given.str.extract(_TAGGED))
    core = parts[1]
    cell_core = set(pd.Index(cells.astype(str)).str.extract(_BARCODE)[0].dropna())
    tag_totals = tags.dropna().value_counts()
    other_tags = [
        t
        for t, cnt in tag_totals.items()
        if t != dom_tag and cnt >= _SCOPED_IMPLICIT_MIN_ROWS
    ]
    if not other_tags:
        return True
    in_cells = core.notna() & tags.notna() & core.isin(cell_core)
    hit_counts = tags[in_cells].value_counts()
    second_cov = max(
        float(hit_counts.get(t, 0)) / float(tag_totals[t]) for t in other_tags
    )
    return second_cov == 0.0 or cov >= 2.0 * second_cov


def _is_text(s: Any) -> bool:
    return isinstance(s, pd.Series) and (
        s.dtype.kind in ("O", "U", "S")
        or isinstance(s.dtype, (pd.StringDtype, pd.CategoricalDtype))
    )


def _is_sample_col(name: Any) -> bool:
    return str(name).strip().lower() in _SIDECAR_SAMPLE_COLS


def _sample_cols_first(frame: pd.DataFrame) -> list[str]:
    return sorted(map(str, frame.columns), key=lambda c: not _is_sample_col(c))


def _sample_key(s: Any) -> dict[str, int] | None:
    """Row of each lower-case value, when the column names each sample once."""
    if not _is_text(s):
        return None
    # barcodes make it a cell-level table
    head = s.iloc[:50].astype("string")
    if head.str.contains(_BARCODE_ANY, regex=True, case=False).any():
        return None
    vals = s.astype("string").str.strip().str.lower()
    if vals.isna().any() or vals.eq("").any() or vals.duplicated().any():
        return None
    return {str(v): i for i, v in enumerate(vals)}


def _scope_df_to_unit_candidates(
    frame: pd.DataFrame,
    unit_ids: list[str],
    forms: dict[str, KeyForms],
) -> list[tuple[str, np.ndarray]]:
    if not unit_ids or len(frame) <= 1:
        return []
    want = {u.lower() for u in unit_ids}
    out: list[tuple[str, np.ndarray]] = []
    for col in frame.columns:
        if not _is_sample_col(col):
            continue
        s = frame[col]
        if not _is_text(s):
            continue
        kf = forms.setdefault(str(col), KeyForms(s))
        low_vals = kf.get(
            "lower_vals", lambda s=s: s.astype("string").str.strip().str.lower()
        )
        mask = low_vals.isin(want).fillna(value=False).to_numpy()
        idx = np.flatnonzero(mask)
        if 0 < len(idx) < len(frame):
            out.append((str(col), idx))
    return out


def _locate_direct(
    obs: pd.DataFrame,
    frame: pd.DataFrame,
    unit_ids: list[str],
    forms: dict[str, KeyForms],
    *,
    exclude_cols: set[str] | None = None,
    allow_tag_scope: bool = True,
) -> tuple[str | None, np.ndarray]:
    exclude = exclude_cols or set()
    best: str | None = None
    rows = np.full(len(obs), -1, dtype=np.int64)
    hits = 0
    needed = max(1, math.ceil(_MIN_COVERAGE * min(len(obs), len(frame))))
    for col in frame.columns:
        if str(col) in exclude:
            continue
        keys = frame[col]
        # numeric columns join on row numbers, bar explicit cell/entity ID headers
        if not isinstance(keys, pd.Series) or (
            not _is_text(keys) and str(col).lower() not in CELL_ID_HEADERS
        ):
            continue
        column = forms.setdefault(str(col), KeyForms(keys))
        if column.n_unique == 0:
            continue
        if column.n_unique < needed and (
            not allow_tag_scope
            or not column.given[:50].str.contains(_BARCODE_ANY, regex=True).any()
        ):
            continue
        found = match_cells(obs.index, column, unit_ids)
        n = int((found >= 0).sum())
        if n == 0:
            continue
        ok = n >= needed or (
            allow_tag_scope
            and _passes_scoped_coverage(obs.index, column, found, n, unit_ids)
        )
        if ok and n > hits:
            best, rows, hits = str(col), found, n
        if hits == len(obs):
            break
    if best is None:
        return None, np.full(len(obs), -1, dtype=np.int64)
    return best, rows


def locate(
    obs: pd.DataFrame,
    frame: pd.DataFrame,
    sample: str | Iterable[str] | None = None,
    forms: dict[str, KeyForms] | None = None,
) -> tuple[str | None, np.ndarray]:
    """
    Find the column of `frame` that names the cells of `obs`.

    Returns the column and each cell's row in `frame`. The column is None
    when no column covers enough cells to be this unit's annotation. `forms`
    keeps the key columns' spellings between calls on the same `frame`.
    """
    forms = {} if forms is None else forms
    if len(obs) == 0 or frame.empty:
        return None, np.full(len(obs), -1, dtype=np.int64)
    unit_ids = _clean_unit_ids(sample)
    # unit's rows first; sibling samples share barcodes
    for scope_col, sub_idx in _scope_df_to_unit_candidates(frame, unit_ids, forms):
        sub_frame = frame.iloc[sub_idx].reset_index(drop=True)
        excl = {scope_col} if frame.shape[1] > 1 else set()
        sub_key, sub_rows = _locate_direct(
            obs,
            sub_frame,
            unit_ids,
            {},
            exclude_cols=excl,
            allow_tag_scope=False,
        )
        if sub_key is not None:
            full_rows = np.full(len(obs), -1, dtype=np.int64)
            hit_mask = sub_rows >= 0
            full_rows[hit_mask] = sub_idx[sub_rows[hit_mask]]
            return sub_key, full_rows

    return _locate_direct(obs, frame, unit_ids, forms, allow_tag_scope=True)


def locate_sample_sidecar(
    obs: pd.DataFrame,
    frame: pd.DataFrame,
    unit_ids: str | Iterable[str] | None = None,
) -> tuple[str | None, np.ndarray]:
    """
    Join a series-level sample annotation table (one row per sample) onto `obs`.

    Matches a unique-key column of `frame` to the unit's sample or member ID, or
    to a sample column in `obs`.
    """
    empty_rows = np.full(len(obs), -1, dtype=np.int64)
    if len(obs) == 0 or frame.empty or frame.shape[1] < 2:  # noqa: PLR2004
        return None, empty_rows

    keys = [
        (col, lookup)
        for col in _sample_cols_first(frame)
        if (lookup := _sample_key(frame[col])) is not None
    ]
    if not keys:
        return None, empty_rows

    # one row names this unit
    want_ids = [u.lower() for u in _clean_unit_ids(unit_ids)]
    for col, lookup in keys:
        if len(frame) == 1 and not _is_sample_col(col):
            continue
        for wid in want_ids:
            if wid in lookup:
                return col, np.full(len(obs), lookup[wid], dtype=np.int64)

    # pooled matrix: obs already has a sample column
    obs_vals: list[tuple[str, pd.Series, list[str]]] = []
    for ocol in _sample_cols_first(obs):
        if not _is_text(obs[ocol]):
            continue
        ov = obs[ocol].astype("string").str.strip().str.lower()
        uniq = [str(v) for v in ov.dropna().unique() if str(v)]
        if uniq and (len(obs) == 1 or len(uniq) < len(obs)):
            obs_vals.append((ocol, ov, uniq))
    for col, lookup in keys:
        for ocol, ov, uniq in obs_vals:
            if len(uniq) == 1 and not (_is_sample_col(col) and _is_sample_col(ocol)):
                continue
            if sum(v in lookup for v in uniq) / len(uniq) >= 0.5:  # noqa: PLR2004
                rows = ov.astype(object).map(lookup).fillna(-1)
                return col, rows.to_numpy(dtype=np.int64)
    return None, empty_rows


def match_units_to_sample_table(
    row_ids: list[list[str]], frame: pd.DataFrame
) -> tuple[str | None, list[int]]:
    """Match per-unit candidate IDs against a unique-key column of a sample table."""
    if not row_ids or frame.empty or frame.shape[1] < 2:  # noqa: PLR2004
        return None, []
    for col in _sample_cols_first(frame):
        lookup = _sample_key(frame[col])
        if lookup is None:
            continue
        matched: list[int] = []
        for cands in row_ids:
            pos = -1
            for cid in cands:
                if cid.lower() in lookup:
                    pos = lookup[cid.lower()]
                    break
            matched.append(pos)
        n_hit = sum(p >= 0 for p in matched)
        if n_hit >= 1 and (
            n_hit >= math.ceil(0.5 * len(row_ids)) or _is_sample_col(col)
        ):
            return col, matched
    return None, []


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
