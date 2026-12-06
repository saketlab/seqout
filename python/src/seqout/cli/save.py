"""Write a command's rows to the format a file extension names."""

from __future__ import annotations

import importlib
import json
import sys
from typing import TYPE_CHECKING, Any

import duckdb
import pandas as pd

if TYPE_CHECKING:
    from pathlib import Path

FORMATS = ".csv, .tsv, .json, .xlsx, .parquet or .rds"


def _flat(value: Any) -> Any:
    return "; ".join(str(v) for v in value) if isinstance(value, list) else value


def _table(rows: list[dict[str, Any]]) -> pd.DataFrame:
    return pd.DataFrame([{k: _flat(v) for k, v in r.items()} for r in rows])


def _for_r(frame: pd.DataFrame) -> pd.DataFrame:
    """Give each column a dtype rdata writes, and keep missing values as NA."""
    out = {}
    for name, col in frame.convert_dtypes().items():
        if pd.api.types.is_string_dtype(col.dtype) or col.dtype == object:
            # rdata takes text only as an object column
            out[name] = col.astype(object).where(col.notna(), None)
        elif col.isna().any():
            out[name] = col
        else:
            # rdata refuses a nullable dtype that has nothing missing
            out[name] = col.to_numpy(dtype=col.dtype.numpy_dtype)
    return pd.DataFrame(out, index=frame.index)


def _optional(module: str, hint: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError:
        msg = f"this format needs {module}: {hint}"
        raise SystemExit(msg) from None


def save_rows(rows: list[dict[str, Any]], save_to: Path | None) -> None:
    """
    Write rows as the extension of save_to says, or TSV on stdout without one.

    JSON and Parquet keep a list value as a list. The table formats join it
    with "; ". An unknown extension gets CSV.
    """
    if save_to is None:
        _table(rows).to_csv(sys.stdout, sep="\t", index=False)
        return
    suffix = save_to.suffix.lower()
    if suffix == ".json":
        save_to.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    elif suffix == ".parquet":
        if not rows:
            # Parquet needs a column; no rows give none
            msg = f"{save_to}: there are no rows to write as Parquet"
            raise SystemExit(msg)
        duckdb.from_df(pd.DataFrame(rows)).write_parquet(str(save_to))
    elif suffix == ".rds":
        writer = _optional("rdata", "pip install 'seqout[counts]'")
        writer.write_rds(save_to, _for_r(_table(rows)))
    elif suffix == ".xls":
        msg = "legacy .xls is not supported; use .xlsx instead"
        raise SystemExit(msg)
    elif suffix == ".xlsx":
        _optional("openpyxl", "pip install 'seqout[excel]'")
        _table(rows).to_excel(save_to, index=False)
    else:
        # CRLF, as the csv module wrote these files before
        sep = "\t" if suffix == ".tsv" else ","
        _table(rows).to_csv(save_to, sep=sep, index=False, lineterminator="\r\n")
