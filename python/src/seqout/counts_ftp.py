"""
FTP transport for supplementary files, with HTTPS fallback.

FTP SIZE detects truncation. Hard FTP failures route subsequent transfers to HTTPS.
SEQOUT_SOCKS_PROXY=host:port requires pysocks.
"""

from __future__ import annotations

import contextlib
import ftplib
import logging
import os
import socket
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from seqout.helpers import part_path

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)

_TIMEOUT = 60
_FTP_TRIES = 3


def _retry_pause(attempt: int) -> None:
    time.sleep(attempt + 1)


_ftp_blocked = False


def ftp_unavailable() -> bool:
    return _ftp_blocked


def _mark_unavailable(reason: str) -> None:
    global _ftp_blocked  # noqa: PLW0603
    if not _ftp_blocked:
        logger.info("FTP unusable (%s); using HTTPS for the rest of this run", reason)
    _ftp_blocked = True


def _socks_proxy() -> tuple[str, int] | None:
    """Parse SEQOUT_SOCKS_PROXY=host[:port], or return None when unset."""
    proxy = os.environ.get("SEQOUT_SOCKS_PROXY", "").strip()
    if not proxy:
        return None
    host, _, port = proxy.partition(":")
    return host, int(port or "1080")


class _SocksFTP(ftplib.FTP):
    """FTP client whose control and passive data sockets route via SOCKS5."""

    def __init__(self, proxy: tuple[str, int], *, timeout: float) -> None:
        super().__init__(timeout=timeout)
        self._proxy = proxy

    def _open_socks(self, host: str, port: int) -> socket.socket:
        try:
            import socks  # noqa: PLC0415
        except ImportError as e:
            msg = "SEQOUT_SOCKS_PROXY needs pysocks: pip install 'seqout[socks]'"
            raise ImportError(msg) from e
        sock = socks.socksocket(socket.AF_INET, socket.SOCK_STREAM)
        sock.set_proxy(socks.SOCKS5, self._proxy[0], self._proxy[1])
        if self.timeout is not None:
            sock.settimeout(self.timeout)
        sock.connect((host, port))
        return sock

    def connect(
        self,
        host: str = "",
        port: int = 0,
        timeout: float = -999,
        source_address: tuple[str, int] | None = None,
    ) -> str:
        if host != "":
            self.host = host
        if port > 0:
            self.port = port
        if timeout != -999:  # noqa: PLR2004
            self.timeout = timeout
        if source_address is not None:
            self.source_address = source_address
        self.sock = self._open_socks(self.host, self.port)
        self.af = self.sock.family
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(
        self, cmd: str, rest: Any = None
    ) -> tuple[socket.socket, int | None]:
        if not self.passiveserver:
            return super().ntransfercmd(cmd, rest)
        size = None
        host, port = self.makepasv()
        conn = self._open_socks(host, port)
        try:
            if rest is not None:
                self.sendcmd(f"REST {rest}")
            resp = self.sendcmd(cmd)
            if resp[0] == "2":
                resp = self.getresp()
            if resp[0] != "1":
                raise ftplib.error_reply(resp)  # noqa: S321
        except BaseException:
            conn.close()
            raise
        if resp[:3] == "150":
            size = ftplib.parse150(resp)  # noqa: S321
        return conn, size


def _connect(host: str) -> ftplib.FTP:
    # NCBI dual-stack FTP needs an explicit IPv4 address for pysocks
    addr = str(socket.getaddrinfo(host, 21, socket.AF_INET)[0][4][0])
    proxy = _socks_proxy()
    ftp = (
        _SocksFTP(proxy, timeout=_TIMEOUT) if proxy else ftplib.FTP(timeout=_TIMEOUT)  # noqa: S321
    )
    ftp.connect(addr, 21)
    ftp.login("anonymous", "guest@")
    ftp.set_pasv(True)
    ftp.voidcmd("TYPE I")
    return ftp


def fetch(url: str, dest: Path) -> bool:
    """
    Download one ftp:// or HTTPS-mirrored FTP URL.

    False asks the caller to use HTTPS. The .part file is renamed after SIZE
    matches, so interrupted transfers stay out of cache. Its bytes are kept
    and the next attempt, FTP or HTTPS, asks only for the rest.
    """
    if _ftp_blocked:
        return False

    parsed = urlparse(url.replace("https://", "ftp://", 1))
    if not parsed.hostname or not parsed.path:
        return False

    # the HTTPS downloader's name for it too, so either resumes the other's bytes
    part = part_path(dest)
    expected: int | None = None
    for attempt in range(_FTP_TRIES):
        connected = False
        have = 0
        try:
            ftp = _connect(parsed.hostname)
            connected = True
            try:
                expected = ftp.size(parsed.path)
                dest.parent.mkdir(parents=True, exist_ok=True)
                have = part.stat().st_size if part.exists() else 0
                if expected is None or have > expected:
                    # nothing to check the kept bytes against, or not this file
                    have = 0
                if have != expected or not have:
                    with part.open("ab" if have else "wb") as f:
                        ftp.retrbinary(
                            f"RETR {parsed.path}",
                            f.write,
                            blocksize=1 << 20,
                            rest=have or None,
                        )
            finally:
                with contextlib.suppress(Exception):
                    ftp.quit()
        except ftplib.all_errors as e:  # all_errors includes OSError
            # port 21 refusal on connect marks FTP unusable for the run
            connect_errors = (
                socket.gaierror,
                ConnectionError,
                socket.timeout,
                ftplib.error_proto,
            )
            if not connected and isinstance(e, connect_errors):
                _mark_unavailable(f"{type(e).__name__}: {e}")
                break
            got_now = part.stat().st_size if part.exists() else 0
            # a mid-transfer drop that advanced .part reconnects and resumes
            if connected and attempt < _FTP_TRIES - 1 and got_now > have:
                logger.info(
                    "FTP dropped for %s (%s); resuming from %d bytes (attempt %d/%d)",
                    url,
                    e,
                    got_now,
                    attempt + 1,
                    _FTP_TRIES,
                )
                _retry_pause(attempt)
                continue
            logger.debug("FTP failed for %s (%s); falling back to HTTPS", url, e)
            break

        got = part.stat().st_size if part.exists() else 0
        if expected is not None and got != expected:
            if have < got < expected and attempt < _FTP_TRIES - 1:
                logger.info(
                    "FTP short read for %s (%d/%d bytes); resuming (attempt %d/%d)",
                    url,
                    got,
                    expected,
                    attempt + 1,
                    _FTP_TRIES,
                )
                _retry_pause(attempt)
                continue
            logger.warning(
                "FTP short read for %s: %d of %d bytes, falling back to HTTPS",
                url,
                got,
                expected,
            )
            break

        part.replace(dest)
        return True
    return False
