import logging
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import pandas as pd

from seqout.constants import (
    COUNTRY_ALPHA2_TO_ALPHA3,
    COUNTRY_ALPHA3_TO_ALPHA2,
    COUNTRY_CODE_MAP,
    COUNTRY_NAME_ALIASES,
    COUNTRY_NAME_MAP,
)
from seqout.models.api_models import RunFile, StudyRunsResult

logger = logging.getLogger(__name__)

StudyRunDownloadMode = Literal["fastq", "sra", "sra_lite"]


def _run_files_to_fetch(
    runs: Iterable[StudyRunsResult], mode: StudyRunDownloadMode | None
) -> list[RunFile]:
    """Pick each run's files in `mode`. Skip runs not served so, fail if all are."""
    per_run = [(r.run_accession, r.files(mode)) for r in runs]
    files = [f for _, fs in per_run for f in fs]
    if not files:
        msg = f"No run is served as {mode or 'any downloadable copy'}."
        raise ValueError(msg)
    missing = [acc for acc, fs in per_run if not fs]
    if missing:
        logger.warning(
            "%d of %d runs have no %s copy and are skipped: %s",
            len(missing),
            len(per_run),
            mode or "downloadable",
            ", ".join(missing),
        )
    return files


def _url_destinations(
    urls: list[str], out_dir: Path, names: list[str] | None = None
) -> dict[str, Path]:
    """Map each normalised URL to its path in out_dir, named by `names` if given."""
    dest: dict[str, Path] = {}
    for url, name in zip(urls, names or [None] * len(urls), strict=True):
        normalized = _normalize_url(url)
        dest[normalized] = out_dir / (name or normalized.split("/")[-1])
    return dest


def _md5_by_url(urls: list[str], md5s: list[str | None] | None) -> dict[str, str]:
    """Key each checksum by its normalised URL, as `_url_destinations` keys paths."""
    return {
        _normalize_url(u): m for u, m in zip(urls, md5s or [], strict=bool(md5s)) if m
    }


def _normalize_num_workers(num_workers: int | None) -> int:
    if num_workers is None:
        cpu_count = os.cpu_count() or 1
        num_workers = max(1, cpu_count - 2)

    return num_workers


def _normalize_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url)

    if parsed.scheme == "ftp":
        url = url.replace("ftp://", "https://", 1)
    elif parsed.scheme == "":
        url = "https://" + url

    return url


_COUNTRY_NAME_LOWER: dict[str, str] = {
    k.lower(): v for k, v in COUNTRY_NAME_MAP.items()
}


def country_name_to_code(name: str, *, alpha2: bool = False) -> str | None:
    """
    Return the ISO 3166-1 code for a country name, or None.

    Returns an alpha-3 code by default (`"IND"`), or alpha-2 (`"IN"`) when
    `alpha2=True`. Matching is case-insensitive and recognises common short
    names such as `"United States"` and `"UK"`.
    """
    cleaned = name.strip()
    a3 = COUNTRY_NAME_MAP.get(cleaned) or _COUNTRY_NAME_LOWER.get(cleaned.lower())
    if a3 is None:
        alias = COUNTRY_NAME_ALIASES.get(cleaned.lower())
        if alias and len(alias) == 2:  # noqa: PLR2004
            return alias if alpha2 else None
        a3 = alias
    if a3 is None:
        return None
    return COUNTRY_ALPHA3_TO_ALPHA2.get(a3) if alpha2 else a3


def country_code_to_name(code: str) -> str | None:
    """
    Return the country name for an ISO 3166-1 alpha-2 or alpha-3 code, or None.

    Accepts both `"IN"` and `"IND"`, case-insensitively.
    """
    key = code.strip().upper()
    if len(key) == 2:  # noqa: PLR2004
        key = COUNTRY_ALPHA2_TO_ALPHA3.get(key, "")
    return COUNTRY_CODE_MAP.get(key)


def _normalize_country_alpha2(code: str) -> str:
    """Accept an alpha-2 code, alpha-3 code, or country name for `/country/{code}`."""
    raw = code.strip()
    up = raw.upper()
    if up in COUNTRY_ALPHA3_TO_ALPHA2:
        return COUNTRY_ALPHA3_TO_ALPHA2[up]
    if up in ("TWN", "HKG"):
        return COUNTRY_NAME_ALIASES[up.lower()]
    if len(up) != 2:  # noqa: PLR2004
        found = country_name_to_code(raw, alpha2=True)
        if found:
            return found
    return up


def _characteristics(channel: Any) -> dict[str, str]:
    """One channel's characteristics as a flat mapping across backends."""
    raw = getattr(channel, "characteristics", None)
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    out: dict[str, str] = {}
    for item in raw or []:
        if isinstance(item, dict):
            tag, text = item.get("@tag"), item.get("#text")
            if tag is not None:
                out[str(tag)] = str(text)
    return out


# ArrayExpress exposes these as flat sample attributes
_AE_ATTRS = (
    "source_name",
    "organism",
    "organism_part",
    "cell_type",
    "disease",
    "library_strategy",
    "library_source",
    "library_selection",
)


def sample_frame(samples: Iterable[Any]) -> pd.DataFrame:
    """
    Build a sample-characteristics DataFrame indexed by accession.

    GEO carries attributes per channel. ArrayExpress carries them as flat sample
    attributes.

        design = sample_frame(sq.fetch_samples("GSE297547"))
        design.loc["GSM8994520", "tissue"]
    """
    rows = []
    for s in samples:
        row = {"sample": s.accession, "title": getattr(s, "title", None)}
        channels = getattr(s, "channels", None) or []
        for channel in channels:
            row.update(_characteristics(channel))
        if not channels:
            row.update(
                {a: v for a in _AE_ATTRS if (v := getattr(s, a, None)) is not None}
            )
        rows.append(row)
    frame = pd.DataFrame(rows)
    return frame.set_index("sample") if not frame.empty else frame


def resolve_publication_id(
    ident: str | int | None = None,
    *,
    pmid: str | int | None = None,
    doi: str | None = None,
) -> tuple[str | None, str | None]:
    """
    Split a positional PubMed ID or DOI into ``(pmid, doi)``.

    Bare PubMed IDs are digits; bare DOIs start with ``10.``. Raises
    ``ValueError`` when neither or both are supplied, or when ``ident`` is
    ambiguous.
    """
    if ident is not None:
        if pmid is not None or doi is not None:
            msg = "give id or pmid/doi, not both"
            raise ValueError(msg)
        if isinstance(ident, bool):
            msg = "id must be a PubMed ID or DOI, not a bool"
            raise ValueError(msg)
        text = str(ident).strip()
        if text.startswith("10."):
            doi = text
        elif text.isdigit():
            pmid = text
        else:
            msg = (
                f"{ident!r} is neither a PubMed ID nor a DOI. "
                "A PubMed ID is digits; a DOI starts with '10.'. "
                "Pass pmid= or doi= to say which it is."
            )
            raise ValueError(msg)
    if pmid is not None and doi is not None:
        msg = "give pmid or doi, not both"
        raise ValueError(msg)
    if pmid is not None:
        if isinstance(pmid, bool):
            msg = "pmid must be a string or integer"
            raise ValueError(msg)
        pmid = str(pmid).strip() or None
    if doi is not None:
        doi = str(doi).strip() or None
    if not pmid and not doi:
        msg = "give id, pmid, or doi"
        raise ValueError(msg)
    return pmid, doi
