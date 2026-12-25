import contextvars
import functools
import hashlib
import http.client
import logging
import lzma
import os
import random
import re
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
import urllib3.exceptions
from pydantic import BaseModel
from requests.adapters import HTTPAdapter

from seqout.exception import SeqoutError

try:
    _USER_AGENT = f"seqout-lib/{version('seqout')}"
except PackageNotFoundError:  # editable/uninstalled tree
    _USER_AGENT = "seqout-lib"

# NCBI uses Forbidden for throttling
_RETRYABLE_STATUS_CODES = {403, 408, 429, 500, 502, 503, 504}
_RANGE_NOT_SATISFIABLE = 416
_PARTIAL_CONTENT = 206
_MAX_RETRY_AFTER = 120

logger = logging.getLogger(__name__)

# shared session reuses TCP and TLS: these hosts throttle connection churn
_session = requests.Session()
_session.headers["User-Agent"] = _USER_AGENT
_adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32)
_session.mount("https://", _adapter)
_session.mount("http://", _adapter)


def _backoff(attempt: int, max_wait: int) -> float:
    """Full-jitter backoff spreads throttled workers over the retry window."""
    return random.uniform(0, min(2**attempt, max_wait))  # noqa: S311


def _retry_after(exc: Exception, fallback: float) -> float:
    response = getattr(exc, "response", None)
    if response is None:
        return fallback
    try:
        after = float(response.headers.get("Retry-After", fallback))
    except (TypeError, ValueError):
        return fallback
    else:
        return min(after, _MAX_RETRY_AFTER)


class _TruncatedTransferError(OSError):
    """Server ended a transfer before all advertised bytes arrived."""


def _is_retryable(exc: Exception) -> bool:
    if isinstance(exc, requests.HTTPError):
        return (
            exc.response is not None
            and exc.response.status_code in _RETRYABLE_STATUS_CODES
        )

    return isinstance(
        exc,
        (
            requests.ConnectionError,
            requests.Timeout,
            requests.exceptions.ChunkedEncodingError,
            urllib3.exceptions.HTTPError,
            http.client.HTTPException,
            ssl.SSLError,
            TimeoutError,
            ConnectionError,
            _TruncatedTransferError,
        ),
    )


def encode_params(params: dict | None) -> dict | None:
    """Query values as the server reads them: lowercase bools, no None."""
    if params is None:
        return None
    return {
        k: ("true" if v else "false") if isinstance(v, bool) else v
        for k, v in params.items()
        if v is not None
    }


def _send_req[T: BaseModel](
    method: str,
    url: str,
    *,
    params: dict | None = None,
    headers: dict | None = None,
    json: dict | None = None,
    timeout: int,
    num_retries: int,
    max_wait: int,
    stream: bool = False,
    response_model: type[T] | None = None,
    **kwargs: Any,
) -> T | str:
    for attempt in range(num_retries):
        try:
            r = _session.request(
                method,
                url,
                params=params,
                headers={"User-Agent": _USER_AGENT, **(headers or {})},
                json=json,
                timeout=timeout,
                stream=stream,
                **kwargs,
            )

            r.raise_for_status()
            # /cite returns BibTeX. Text endpoints bypass model validation.
            if response_model is None:
                return r.text
            return response_model.model_validate(r.json())
        except requests.RequestException as exc:
            if not _is_retryable(exc) or attempt == num_retries - 1:
                raise

            wait = _retry_after(exc, _backoff(attempt, max_wait))
            logger.warning(
                "failed to send %s req to %s (attempt %d/%d, retrying in %.0fs) - %s",
                method,
                url,
                attempt + 1,
                num_retries,
                wait,
                exc,
            )

            time.sleep(wait)

    raise RuntimeError(f"failed after {num_retries} retries")


# NCBI and ENA throttle on connection count: past this, more workers are slower
_MAX_DOWNLOAD_WORKERS = 8


def _download_workers(num_workers: int | None) -> int:
    if num_workers is not None:
        return num_workers
    return max(1, min(_MAX_DOWNLOAD_WORKERS, (os.cpu_count() or 1) - 2))


def part_path(dest: Path) -> Path:
    """
    Where the bytes of `dest` are kept until all of them arrive.

    FTP, HTTPS, a refresh and the cache report each need this name, and a
    transfer resumes only if they spell it alike.
    """
    return dest.with_name(dest.name + ".part")


def partial_paths(dest: Path) -> list[Path]:
    """Every file a downloader can leave for `dest`: partials and their state."""
    return [
        part_path(dest),
        *(
            dest.with_name(f"{dest.name}.{tool}{suffix}")
            for tool, state in _STATE_SUFFIX.items()
            for suffix in ("", state)
        ),
    ]


def _md5_matches(path: Path, want: str) -> bool:
    with path.open("rb") as fh:
        seen = hashlib.file_digest(fh, "md5")
    return seen.hexdigest().lower() == want.strip().lower()


def _check_md5(path: Path, want: str | None) -> None:
    """Delete a download whose checksum is wrong, so no later run reuses it."""
    if want and not _md5_matches(path, want):
        path.unlink(missing_ok=True)
        msg = f"checksum mismatch for {path.name}; deleted"
        raise SeqoutError(msg)


# accelerators and their state-file suffixes, best first
_STATE_SUFFIX = {"aria2c": ".aria2", "axel": ".st"}
_ACCELERATORS = tuple(_STATE_SUFFIX)
# shared by the files in flight
_MAX_CONNECTIONS = 8


def external_downloader() -> str | None:
    """
    Name the download accelerator to use, or None for the built-in downloader.

    SEQOUT_DOWNLOADER picks one: "aria2c", "axel", "builtin", or "auto" (the
    default). "auto" takes aria2c and installs the pinned build on first use
    when there is none, then axel. SEQOUT_INSTALL_ARIA2C=false turns the
    install off.
    """
    want = os.environ.get("SEQOUT_DOWNLOADER", "auto").strip().lower() or "auto"
    if want == "builtin":
        return None
    if want not in ("auto", *_ACCELERATORS):
        msg = (
            f"SEQOUT_DOWNLOADER={want!r}: use one of auto, "
            f"{', '.join(_ACCELERATORS)}, builtin"
        )
        raise ValueError(msg)
    if (
        want == "auto"
        and os.environ.get("SEQOUT_INSTALL_ARIA2C", "").lower()
        not in ("0", "false", "no")
        and not _tool_path("aria2c")
    ):
        _auto_install()
    for tool in _ACCELERATORS if want == "auto" else (want,):
        if _tool_path(tool):
            return tool
    if want != "auto":
        logger.warning("%s is not installed; using the built-in downloader", want)
    return None


def _tool_path(tool: str) -> str | None:
    """Find a tool on PATH, or the aria2c that `install_aria2c()` put in place."""
    found = shutil.which(tool)
    if found or tool != "aria2c":
        return found
    from seqout.aria2 import aria2c_path  # noqa: PLC0415

    installed = aria2c_path()
    return str(installed) if installed else None


_AUTO_INSTALL_LOCK = threading.Lock()


@functools.cache
def _auto_install() -> None:
    """Install aria2c, once per process. A failure leaves the other downloaders."""
    with _AUTO_INSTALL_LOCK:
        from seqout import aria2  # noqa: PLC0415

        if aria2.install_failed_recently():
            return
        logger.warning(
            "installing aria2c for faster downloads; "
            "SEQOUT_INSTALL_ARIA2C=false turns this off"
        )
        try:
            aria2.install_aria2c()
        except (SeqoutError, OSError, ValueError, requests.RequestException) as e:
            logger.warning("aria2c was not installed (%s); not tried again today", e)
            aria2.note_install_failure()


def _run_quietly(cmd: list[str]) -> int:
    out = subprocess.DEVNULL
    return subprocess.run(cmd, check=False, stdout=out, stderr=out).returncode  # noqa: S603


def _run_aria2_batch(
    program: str,
    batch: dict[str, Path],
    workers: int,
    per_file: int,
) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        listing, unfinished = Path(tmp) / "in.txt", Path(tmp) / "left.txt"
        listing.write_text(
            "".join(
                f"{url}\n  dir={path.parent}\n  out={path.name}\n"
                for url, path in batch.items()
            )
        )
        _run_quietly(
            [
                program,
                f"--input-file={listing}",
                # what did not finish is written here on the way out
                f"--save-session={unfinished}",
                f"--max-concurrent-downloads={workers}",
                f"--max-connection-per-server={per_file}",
                f"--split={per_file}",
                "--min-split-size=1M",
                "--continue=true",
                "--auto-file-renaming=false",
                "--file-allocation=none",
                "--auto-save-interval=5",
                "--connect-timeout=30",
                "--timeout=60",
                "--max-tries=5",
                "--retry-wait=5",
                "--summary-interval=0",
                "--console-log-level=warn",
                f"--user-agent={_USER_AGENT}",
            ],
        )
        # no list of what is left means aria2c did not exit on its own
        left = unfinished.read_text() if unfinished.exists() else None
    # whole tokens: a failed "x.gz.tbi" must not hold "x.gz" back
    if left is None:
        return []
    unfinished_urls = set(left.split())
    return [u for u in batch if u not in unfinished_urls]


def _as_https(url: str) -> str:
    """Spell an ftp:// URL as https:// and leave any other URL as it is."""
    return "https://" + url.removeprefix("ftp://") if url.startswith("ftp://") else url


def _accelerate(tool: str, jobs: dict[str, Path], workers: int) -> list[str]:
    """
    Fetch files with aria2c or axel, and return the URLs that arrived whole.

    Each file is written beside its destination under the tool's own name
    ("x.gz.aria2c"), where the tool resumes it from its own state file, and is
    renamed only when whole. A ".part" is the built-in downloader's and holds
    a plain prefix of the file. A segmented download must never be taken for one.
    """
    workers = max(1, min(workers, len(jobs)))
    per_file = max(1, _MAX_CONNECTIONS // workers)
    state = _STATE_SUFFIX[tool]
    program = _tool_path(tool) or tool
    scratch = {url: dest.with_name(f"{dest.name}.{tool}") for url, dest in jobs.items()}

    def stateless(path: Path) -> bool:
        return path.exists() and not path.with_name(path.name + state).exists()

    for path in scratch.values():
        # without its state file a segmented download looks like a prefix
        if stateless(path):
            path.unlink()

    if tool == "aria2c":
        # never ftp://: aria2c exits clean with wrong bytes when one run takes
        # two files from an FTP host. NCBI and ENA serve the same paths over HTTPS
        todo = {_as_https(u): u for u in scratch}
        batch = {fetch_u: scratch[u] for fetch_u, u in todo.items()}
        finished = _run_aria2_batch(program, batch, workers, per_file)
        ok = [todo[f] for f in finished if stateless(batch[f])]
    else:

        def one(item: tuple[str, Path]) -> bool:
            url, path = item
            cmd = [program, f"--num-connections={per_file}", f"--output={path}"]
            cmd += [f"--user-agent={_USER_AGENT}", "-q"]
            return _run_quietly([*cmd, url]) == 0

        with ThreadPoolExecutor(workers) as pool:
            ok = [
                u
                for u, good in zip(scratch, pool.map(one, scratch.items()), strict=True)
                if good
            ]

    done = []
    for url in ok:
        path = scratch[url]
        if stateless(path):
            dest = jobs[url]
            path.replace(dest)
            for leftover in partial_paths(dest):
                leftover.unlink(missing_ok=True)
            done.append(url)
    return done


# past this many files, count files and do not ask for sizes
_MAX_SIZED = 64
_progress_shown: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "seqout_progress_shown", default=False
)


def _remote_size(url: str) -> int | None:
    """Ask the server how long a file is. None when it does not say."""
    # NCBI serves the same path over both schemes
    url = _as_https(url)
    try:
        # identity: the length of the file, not of a compressed transfer
        r = _session.head(
            url,
            headers={"Accept-Encoding": "identity"},
            allow_redirects=True,
            timeout=10,
        )
    except requests.RequestException:
        return None
    length = r.headers.get("Content-Length", "")
    return int(length) if r.ok and length.isdigit() and int(length) > 0 else None


def _bytes_on_disk(dest: Path) -> int:
    """Bytes of `dest` on disk, whichever downloader holds them."""
    if dest.exists():
        return dest.stat().st_size
    arrived = 0
    partials = [
        part_path(dest),
        *(dest.with_name(f"{dest.name}.{t}") for t in _STATE_SUFFIX),
    ]
    for path in partials:
        try:
            st = path.stat()
        except OSError:
            continue
        # a segmented download is sparse, so its length is not what arrived
        blocks = getattr(st, "st_blocks", None)
        arrived = max(
            arrived, st.st_size if blocks is None else min(st.st_size, blocks * 512)
        )
    return arrived


def _progress(paths: list[Path], sizes: list[int | None]) -> tuple[int, int, bool]:
    """Return (done, total, in bytes). Files are counted when a size is unknown."""
    if sizes and all(sizes):
        done = sum(
            min(_bytes_on_disk(p), s) for p, s in zip(paths, sizes, strict=True) if s
        )
        return done, sum(s for s in sizes if s), True
    return sum(p.exists() for p in paths), len(paths), False


@contextmanager
def overall_progress(jobs: dict[str, Path], *, show: bool) -> Iterator[None]:
    """
    Show one bar for a whole download: percent of bytes, whoever fetches them.

    The bar reads the files on disk, so it starts where a resumed download
    left off and counts FTP, HTTPS, aria2c and axel alike. A download started
    inside another shows the outer bar only.
    """
    if not show or not jobs or _progress_shown.get():
        yield
        return
    from tqdm.auto import tqdm  # noqa: PLC0415

    paths = list(jobs.values())
    sizes: list[int | None] = [None] * len(paths)
    if len(jobs) <= _MAX_SIZED:
        with ThreadPoolExecutor(_MAX_DOWNLOAD_WORKERS) as pool:
            sizes = list(pool.map(_remote_size, jobs))
    done, total, in_bytes = _progress(paths, sizes)
    bar = tqdm(
        total=total,
        initial=done,
        desc="overall",
        unit="B" if in_bytes else "file",
        unit_scale=in_bytes,
        unit_divisor=1024,
    )
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(0.5):
            bar.n = _progress(paths, sizes)[0]
            bar.refresh()

    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    token = _progress_shown.set(True)
    try:
        yield
    finally:
        _progress_shown.reset(token)
        stop.set()
        watcher.join()
        bar.n = _progress(paths, sizes)[0]
        bar.refresh()
        bar.close()


def download_all(
    jobs: dict[str, Path],
    fetch: Callable[[str, Path], None],
    *,
    num_workers: int | None,
    with_pbar: bool,
    md5s: dict[str, str] | None = None,
) -> None:
    """
    Download every URL to its path, with the fastest downloader there is.

    An accelerator takes the files not yet on disk. `fetch`, the built-in
    downloader, takes what it leaves and the files already present, which it
    checks in place. A new file on NCBI is tried over FTP before `fetch`. A
    checksum in `md5s` is verified whoever fetched the file.
    """
    with overall_progress(jobs, show=with_pbar):
        _download_all(jobs, fetch, num_workers=num_workers, md5s=md5s)


def _on_ncbi(url: str) -> bool:
    """Whether NCBI serves the URL, over FTP as well as its HTTPS gateway."""
    return urlsplit(url).hostname == "ftp.ncbi.nlm.nih.gov"


_DATA_ARCHIVE_EXT_RE = re.compile(
    r"\.(gz|bgz|bz2|xz|tar|tgz|zip|rds|rda|rdata|h5|hdf5|h5ad|h5mu|loom|mtx|parquet)$",
    re.IGNORECASE,
)
_HTML_HEAD_RE = re.compile(rb"^\s*<(?:!doctype\s+html|html\b)", re.IGNORECASE)
_HDF5_SIG = b"\x89HDF\r\n\x1a\n"
_GZIP_MIN_BYTES = 18
_INTEGRITY_CHUNK = 1 << 22
_INTEGRITY_CACHE: dict[tuple[str, str], tuple[int, int]] = {}
_INTEGRITY_LOCK = threading.Lock()


def hdf5_stored_eof(head: bytes) -> int | None:
    """End-of-file address in the 64 bytes after an HDF5 signature."""
    ver = head[0]
    if ver in (0, 1):
        # size-of-offsets at file byte 13, EOF triple after a versioned prelude
        offsets, prelude = head[5], (16 if ver == 0 else 20)
    elif ver in (2, 3):
        # size-of-offsets at file byte 9, EOF triple at file byte 12
        offsets, prelude = head[1], 4
    else:
        return None
    if offsets not in (2, 4, 8):
        return None
    return int.from_bytes(head[prelude + 2 * offsets : prelude + 3 * offsets], "little")


def _check_hdf5_bytes(path: Path, size: int) -> str | None:
    try:
        with path.open("rb") as fh:
            head = fh.read(72)[8:]
    except OSError:
        return "unreadable HDF5 file"
    if len(head) < 64:  # noqa: PLR2004
        return "truncated HDF5 file"
    stored_eof = hdf5_stored_eof(head)
    if stored_eof and size < stored_eof:
        return f"truncated HDF5 file ({size} bytes on disk, {stored_eof} expected)"
    return None


def _stream_verify(path: Path, kind: str) -> str | None:
    from seqout.counts_io import InflateError, _open  # noqa: PLC0415

    try:
        with _open(path, "rb") as fh:
            while fh.read(_INTEGRITY_CHUNK):
                pass
    except (OSError, EOFError, zlib.error, InflateError, lzma.LZMAError):
        return f"corrupted or truncated {kind} archive"
    return None


def check_file_integrity(path: Path, final_path: Path | None = None) -> str | None:
    """
    Check that an archive or compressed file is complete.

    Returns None for an intact file or an unrecognised format, else the reason.
    """
    target = final_path or path
    if not path.exists():
        return "file missing"
    try:
        st = path.stat()
    except OSError:
        return "unreadable file"
    sz = st.st_size
    is_data = bool(_DATA_ARCHIVE_EXT_RE.search(target.name))
    if sz == 0:
        return "empty file (0 bytes)" if is_data else None

    cache_key = (str(path.resolve()), str(target))
    stamp = (sz, st.st_mtime_ns)
    with _INTEGRITY_LOCK:
        if _INTEGRITY_CACHE.get(cache_key) == stamp:
            return None

    try:
        with path.open("rb") as fh:
            head = fh.read(32)
    except OSError:
        return "unreadable file"

    err: str | None = None
    if head.startswith(b"\x1f\x8b"):
        if sz < _GZIP_MIN_BYTES:
            err = "truncated gzip archive"
        else:
            err = _stream_verify(path, "gzip")
    elif head.startswith(b"BZh"):
        err = _stream_verify(path, "bz2")
    elif head.startswith(b"\xfd7zXZ\x00"):
        err = _stream_verify(path, "xz")
    elif head.startswith(_HDF5_SIG):
        err = _check_hdf5_bytes(path, sz)
    elif head.startswith(b"PK\x03\x04") and target.name.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(path) as zf:
                zf.infolist()
        except (zipfile.BadZipFile, OSError):
            err = "corrupted or truncated zip archive"
    elif is_data and _HTML_HEAD_RE.match(head):
        err = "HTML error page received instead of data file"

    if err is None:
        with _INTEGRITY_LOCK:
            _INTEGRITY_CACHE[cache_key] = stamp
    return err


def _check_integrity_or_retry(
    url: str,
    dest: Path,
    fetch: Callable[[str, Path], None],
    md5: str | None,
) -> None:
    """Delete a corrupt download and fetch it once more."""
    err = check_file_integrity(dest)
    if err is None:
        return
    logger.warning(
        "%s failed integrity check (%s); deleting partial copy and retrying fresh",
        dest.name,
        err,
    )
    dest.unlink(missing_ok=True)
    for leftover in partial_paths(dest):
        leftover.unlink(missing_ok=True)
    fetch(_as_https(url), dest)
    for leftover in partial_paths(dest):
        leftover.unlink(missing_ok=True)
    _check_md5(dest, md5)
    err2 = check_file_integrity(dest)
    if err2 is not None:
        dest.unlink(missing_ok=True)
        msg = f"{dest.name} failed integrity check after retry ({err2}); deleted"
        raise SeqoutError(msg)


def _download_all(
    jobs: dict[str, Path],
    fetch: Callable[[str, Path], None],
    *,
    num_workers: int | None,
    md5s: dict[str, str] | None,
) -> None:
    from seqout import counts_ftp  # noqa: PLC0415, it imports this module

    workers = _download_workers(num_workers)
    tool = external_downloader()
    fresh = {u: p for u, p in jobs.items() if not p.exists()}
    if os.environ.get("SEQOUT_SOCKS_PROXY", "").strip():
        # the proxy carries FTP only, so an accelerator must not take these
        fresh = {u: p for u, p in fresh.items() if not _on_ncbi(u)}
    arrived: set[str] = set()
    if tool and fresh:
        for path in fresh.values():
            path.parent.mkdir(parents=True, exist_ok=True)
        # quiet: the overall bar reports for every downloader
        arrived = set(_accelerate(tool, fresh, workers))
        if len(arrived) < len(fresh):
            logger.warning(
                "%s left %d of %d file(s); the built-in downloader takes them",
                tool,
                len(fresh) - len(arrived),
                len(fresh),
            )

    def one(url: str, dest: Path) -> None:
        want_md5 = (md5s or {}).get(url)
        was_fresh = url in fresh
        if url not in arrived:
            # FTP first: the HTTPS gateway throttles and can truncate
            by_ftp = not dest.exists() and _on_ncbi(url) and counts_ftp.fetch(url, dest)
            if not by_ftp:
                fetch(url, dest)
            # what an accelerator left of this file is of no more use
            for path in partial_paths(dest):
                path.unlink(missing_ok=True)
        _check_md5(dest, want_md5)
        if was_fresh or url in arrived:
            _check_integrity_or_retry(url, dest, fetch, want_md5)

    with ThreadPoolExecutor(workers) as pool:
        # worker threads start with an empty context. The copy carries the bar's flag
        futures = [
            pool.submit(contextvars.copy_context().run, one, url, dest)
            for url, dest in jobs.items()
        ]
        _await_downloads(futures)


def _await_downloads(futures: Iterable[Future[None]]) -> None:
    """Wait for every download and raise the first failure."""
    for f in as_completed(list(futures)):
        f.result()


def _download_file(
    url: str,
    dest_path: Path,
    *,
    chunk_size: int,
    num_retries: int,
    timeout: int | tuple[int, int],
    max_wait: int,
    with_pbar: bool,
) -> None:
    dest_path.parent.mkdir(exist_ok=True, parents=True)
    final = dest_path
    # a killed transfer must not leave a short file under the final name
    if not final.exists():
        dest_path = part_path(final)
    already_downloaded = dest_path.stat().st_size if dest_path.exists() else 0

    encoded = False
    for attempt in range(num_retries):
        try:
            # NCBI can report compressed Content-Length for already-compressed payloads
            headers = {"Accept-Encoding": "identity"}
            if already_downloaded > 0:
                headers["Range"] = f"bytes={already_downloaded}-"

            r = _session.get(url, headers=headers, stream=True, timeout=timeout)
            if r.status_code == _RANGE_NOT_SATISFIABLE:
                # "bytes */N": complete only if the file is N long
                named = r.headers.get("Content-Range", "").rpartition("/")[2]
                r.close()
                # a 416 with no length (Apache) does not prove the file is whole
                length = int(named) if named.isdigit() else _remote_size(url)
                if length == already_downloaded:
                    dest_path.replace(final)
                    return
                if length is None and dest_path == final:
                    # nothing to check a finished file against, so it stays
                    return
                dest_path.unlink()
                already_downloaded = 0
                continue

            try:
                r.raise_for_status()
            except Exception:
                r.close()
                raise

            content_length = int(r.headers.get("Content-Length", -1))
            if content_length == -1:
                r.close()
                raise ValueError(f"missing Content-Length header for {url}")

            # some servers ignore Accept-Encoding. Encoded Content-Length is wire size
            encoded = r.headers.get("Content-Encoding") not in (None, "identity")

            if r.status_code == _PARTIAL_CONTENT and encoded:
                # an encoded tail cannot join decoded bytes. Ask for the whole file
                r.close()
                dest_path.unlink(missing_ok=True)
                already_downloaded = 0
                continue
            if r.status_code == _PARTIAL_CONTENT:
                open_mode = "ab"
                resumed_from = already_downloaded
            else:
                open_mode = "wb"
                resumed_from = 0
                already_downloaded = 0
                # the server ignored the Range. Keep it off the copy already in place
                dest_path = part_path(final)

            # tqdm.auto probes ipywidgets at import time and warns in notebooks.
            from tqdm.auto import tqdm  # noqa: PLC0415

            total = resumed_from + content_length
            # suppress per-file bars when an outer overall_progress bar is active
            show_bar = with_pbar and not _progress_shown.get()
            pbar = tqdm(
                total=total,
                initial=resumed_from,
                unit="B",
                unit_scale=True,
                desc=final.name[:40],
                leave=False,
                disable=None if show_bar else True,
            )

            try:
                with dest_path.open(open_mode) as f:
                    for chunk in r.iter_content(chunk_size):
                        if not chunk:
                            continue
                        f.write(chunk)
                        n = len(chunk)
                        already_downloaded += n
                        pbar.update(n)
            finally:
                pbar.close()
                r.close()

            actual_size = dest_path.stat().st_size
            if encoded:
                logger.debug("%s served with Content-Encoding; size check skipped", url)
            elif actual_size != total:
                if actual_size > total:
                    dest_path.unlink(missing_ok=True)
                msg = f"downloaded {actual_size} bytes, expected {total} for {url}"
                raise _TruncatedTransferError(msg)
        except Exception as exc:
            if not _is_retryable(exc) or attempt == num_retries - 1:
                raise

            # resume after the bytes flushed to disk, except for a decoded body
            already_downloaded = (
                0 if encoded or not dest_path.exists() else dest_path.stat().st_size
            )

            wait = _retry_after(exc, _backoff(attempt, max_wait))
            logger.warning(
                "failed to download %s (attempt %d/%d): %s. retrying in %.0fs",
                url,
                attempt + 1,
                num_retries,
                exc,
                wait,
            )
            time.sleep(wait)
        else:
            dest_path.replace(final)
            return

    raise RuntimeError(f"failed to download {url} after {num_retries} retries")
