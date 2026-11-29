"""
Install the aria2c download accelerator from a pinned static build.

Mirrors `R/R/aria2.R`: the same release, the same checksums and the same
place in the per-user data directory.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import platform
import shutil
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

from seqout.exception import SeqoutError

logger = logging.getLogger(__name__)

RELEASE = "static-1.37.0-1"
_STATIC = f"https://github.com/saketkc/aria2/releases/download/{RELEASE}"
_UPSTREAM = "https://github.com/aria2/aria2/releases/download/release-1.37.0"
# each build's archive and sha256. pinned, as the binary runs with the user's rights
_BUILDS = {
    "linux-x86_64": (
        f"{_STATIC}/aria2c-linux-x86_64.tar.gz",
        "6fb140bc2495200700bb32a66641e1f844223d193c90451960a372cff898d7b1",
    ),
    "linux-aarch64": (
        f"{_STATIC}/aria2c-linux-aarch64.tar.gz",
        "0064e386d855af4c30bb37fbdb3aabe6e2d0e827af79dc33f4d11895b4363290",
    ),
    "macos-x86_64": (
        f"{_STATIC}/aria2c-macos-x86_64.tar.gz",
        "7f638743cbf4f5342199c4c7160cf4a969f96d5e62b16be01e5b437216e70fcd",
    ),
    "macos-arm64": (
        f"{_STATIC}/aria2c-macos-arm64.tar.gz",
        "6385be060afff9ca711ea39b040eb988362d3382cabb967ce6b7f54b8971b1a4",
    ),
    "windows-x86_64": (
        f"{_UPSTREAM}/aria2-1.37.0-win-64bit-build1.zip",
        "67d015301eef0b612191212d564c5bb0a14b5b9c4796b76454276a4d28d9b288",
    ),
    "windows-x86": (
        f"{_UPSTREAM}/aria2-1.37.0-win-32bit-build1.zip",
        "35f6514cc5dd7e98a87b3c4c2d25a0754b9b063dbe59bc0f22d483464f61e5b6",
    ),
}
_TRIES = 3
# how long a failed automatic install holds off the next one
_RETRY_AFTER = 24 * 60 * 60
_MACHINES = {
    "amd64": "x86_64",
    "x86_64": "x86_64",
    "x86-64": "x86_64",
    "arm64": "arm64",
    "aarch64": "arm64",
    "x86": "x86",
    "i386": "x86",
    "i686": "x86",
}
_SYSTEMS = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}


def _target() -> str | None:
    """Name the build for this machine, or None when there is none."""
    system = _SYSTEMS.get(platform.system())
    machine = _MACHINES.get(platform.machine().lower())
    if system == "linux" and machine == "arm64":
        machine = "aarch64"
    target = f"{system}-{machine}"
    return target if target in _BUILDS else None


def _tools_dir() -> Path:
    # LOCALAPPDATA is where a Windows program keeps what it installs for itself
    local = os.environ.get("LOCALAPPDATA") if platform.system() == "Windows" else None
    base = os.environ.get("XDG_DATA_HOME") or local or Path.home() / ".local" / "share"
    return Path(base) / "seqout" / "tools" / RELEASE


def _binary() -> str:
    return "aria2c.exe" if platform.system() == "Windows" else "aria2c"


def aria2c_path() -> Path | None:
    """Return the aria2c that `install_aria2c()` put in place, if it did."""
    path = _tools_dir() / _binary()
    return path if path.is_file() and os.access(path, os.X_OK) else None


def _failed_marker() -> Path:
    return _tools_dir().with_name(f"{RELEASE}.failed")


def install_failed_recently() -> bool:
    """Whether `note_install_failure()` was called within the last day."""
    try:
        return time.time() - _failed_marker().stat().st_mtime < _RETRY_AFTER
    except OSError:
        return False


def note_install_failure() -> None:
    """Leave the marker that spares every new process the same failed install."""
    marker = _failed_marker()
    with contextlib.suppress(OSError):
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()


def install_aria2c(*, force: bool = False) -> Path:
    """
    Download an aria2c for this machine and return its path.

    seqout then downloads with several connections to each file. The archive
    comes from a pinned release and is unpacked only if its sha256 is the one
    recorded here. Nothing outside seqout's own data directory is touched, and
    an aria2c already on PATH is used without any of this.

    Args:
        force: Install again over an existing copy.

    Raises:
        SeqoutError: If the release has no build for this machine, or the
            download does not match its checksum.

    """
    target = _target()
    if target is None:
        msg = (
            f"no aria2c build for {platform.system()} {platform.machine()}; "
            "install it with a package manager (conda install -c conda-forge "
            "aria2, brew install aria2, apt install aria2)"
        )
        raise SeqoutError(msg)
    have = aria2c_path()
    if have and not force:
        return have

    # imported here: helpers reaches this module to find the binary
    from seqout.helpers import _download_file  # noqa: PLC0415

    dest = _tools_dir()
    dest.parent.mkdir(parents=True, exist_ok=True)
    url, pinned = _BUILDS[target]
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        archive = Path(tmp) / url.rsplit("/", 1)[-1]
        # short connect timeout: a firewall can drop the handshake silently
        _download_file(
            url,
            archive,
            chunk_size=1 << 20,
            num_retries=_TRIES,
            timeout=(5, 60),
            max_wait=10,
            with_pbar=False,
        )
        got = hashlib.sha256(archive.read_bytes()).hexdigest()
        if got != pinned:
            msg = f"{archive.name} has sha256 {got}, not the pinned one"
            raise SeqoutError(msg)
        unpacked = Path(tmp) / "unpacked"
        if archive.suffix == ".zip":
            with zipfile.ZipFile(archive) as zf:
                # the archive is the pinned one, and zipfile strips ".."
                zf.extractall(unpacked)  # noqa: S202
        else:
            with tarfile.open(archive) as tf:
                tf.extractall(unpacked, filter="data")
        # every archive holds one directory, the binary inside it
        (inner,) = unpacked.iterdir()
        (inner / _binary()).chmod(0o755)
        shutil.rmtree(dest, ignore_errors=True)
        inner.rename(dest)
    logger.info("installed aria2c %s to %s", RELEASE, dest)
    return dest / _binary()
