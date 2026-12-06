"""Resumable downloads: a file under its final name is a finished file."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import requests

from seqout import helpers

BODY = bytes(range(256)) * 40


class _Response:
    def __init__(self, body, status=200, headers=None, fail_after=None):
        self._body = body
        self.status_code = status
        self.headers = {"Content-Length": str(len(body)), **(headers or {})}
        self._fail_after = fail_after

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def iter_content(self, chunk_size):
        sent = 0
        for i in range(0, len(self._body), chunk_size):
            if self._fail_after is not None and sent >= self._fail_after:
                msg = "connection dropped"
                raise requests.ConnectionError(msg)
            chunk = self._body[i : i + chunk_size]
            sent += len(chunk)
            yield chunk

    def close(self):
        pass


class _Server:
    """Serves BODY with Range. `drops` lists how many bytes each call survives."""

    def __init__(self, body=BODY, drops=(), *, ranges=True):
        self.body = body
        self.drops = list(drops)
        self.ranges = ranges
        self.requests = []

    def get(self, _url, headers=None, **_kw):
        start = 0
        asked = (headers or {}).get("Range")
        self.requests.append(asked)
        if asked and self.ranges:
            start = int(asked.removeprefix("bytes=").rstrip("-"))
            if start >= len(self.body):
                return _Response(b"", status=416)
        fail_after = self.drops.pop(0) if self.drops else None
        status = 206 if asked and self.ranges else 200
        return _Response(self.body[start:], status=status, fail_after=fail_after)


@pytest.fixture
def serve(monkeypatch):
    def install(**kw):
        server = _Server(**kw)
        monkeypatch.setattr(helpers._session, "get", server.get)
        monkeypatch.setattr(helpers.time, "sleep", lambda _s: None)
        # the 416 of this server names no length, so a HEAD is asked for it
        monkeypatch.setattr(helpers, "_remote_size", lambda _url: len(server.body))
        return server

    return install


def _download(dest, retries=1, chunk=1024):
    helpers._download_file(
        "https://example.org/x.bin",
        dest,
        chunk_size=chunk,
        num_retries=retries,
        timeout=5,
        max_wait=1,
        with_pbar=False,
    )


def _part(dest):
    return dest.with_name(dest.name + ".part")


def test_a_finished_download_has_its_name_and_no_part(tmp_path, serve):
    serve()
    dest = tmp_path / "x.bin"
    _download(dest)
    assert dest.read_bytes() == BODY
    assert not _part(dest).exists()


def test_a_killed_download_leaves_nothing_under_the_final_name(tmp_path, serve):
    serve(drops=[3000])
    dest = tmp_path / "x.bin"
    with pytest.raises(requests.ConnectionError):
        _download(dest)
    assert not dest.exists()
    assert 0 < _part(dest).stat().st_size < len(BODY)


def test_the_next_run_resumes_from_the_part(tmp_path, serve):
    server = serve(drops=[3000])
    dest = tmp_path / "x.bin"
    with pytest.raises(requests.ConnectionError):
        _download(dest)
    kept = _part(dest).stat().st_size
    _download(dest)
    assert server.requests == [None, f"bytes={kept}-"]
    assert dest.read_bytes() == BODY
    assert not _part(dest).exists()


def test_a_retry_within_one_call_resumes(tmp_path, serve):
    server = serve(drops=[2048, 4096])
    dest = tmp_path / "x.bin"
    _download(dest, retries=5)
    assert dest.read_bytes() == BODY
    assert len(server.requests) == 3
    assert all(r and r.startswith("bytes=") for r in server.requests[1:])


def test_a_server_without_range_support_restarts_cleanly(tmp_path, serve):
    serve(drops=[3000], ranges=False)
    dest = tmp_path / "x.bin"
    with pytest.raises(requests.ConnectionError):
        _download(dest)
    _download(dest)
    # the full body appended to the kept part doubles the head
    assert dest.read_bytes() == BODY


def test_a_part_that_is_already_whole_is_finished(tmp_path, serve):
    server = serve()
    dest = tmp_path / "x.bin"
    _part(dest).write_bytes(BODY)
    _download(dest)
    assert server.requests == [f"bytes={len(BODY)}-"]
    assert dest.read_bytes() == BODY
    assert not _part(dest).exists()


def test_a_file_already_in_place_is_checked_not_refetched(tmp_path, serve):
    server = serve()
    dest = tmp_path / "x.bin"
    dest.write_bytes(BODY)
    _download(dest)
    assert server.requests == [f"bytes={len(BODY)}-"]
    assert dest.read_bytes() == BODY


def test_a_short_file_left_by_an_older_version_is_completed(tmp_path, serve):
    serve()
    dest = tmp_path / "x.bin"
    dest.write_bytes(BODY[:1000])
    _download(dest)
    assert dest.read_bytes() == BODY


def test_a_short_body_under_a_full_content_length_is_refused(tmp_path, monkeypatch):
    # NCBI's HTTPS gateway can end a body early under a correct Content-Length
    monkeypatch.setattr(
        helpers._session,
        "get",
        lambda *_a, **_k: _Response(BODY[:100], headers={"Content-Length": "9999"}),
    )
    dest = tmp_path / "x.bin"
    with pytest.raises(OSError, match="expected 9999"):
        _download(dest)
    assert not dest.exists()


def test_a_missing_content_length_is_refused(tmp_path, monkeypatch):
    response = _Response(BODY)
    del response.headers["Content-Length"]
    monkeypatch.setattr(helpers._session, "get", lambda *_a, **_k: response)
    with pytest.raises(ValueError, match="Content-Length"):
        _download(tmp_path / "x.bin")
    assert not (tmp_path / "x.bin").exists()


def test_a_client_error_is_not_retried(tmp_path, monkeypatch):
    calls = []

    def get(*_a, **_k):
        calls.append(1)
        return _Response(b"", status=404)

    monkeypatch.setattr(helpers._session, "get", get)
    with pytest.raises(requests.HTTPError):
        _download(tmp_path / "x.bin", retries=4)
    assert len(calls) == 1
    assert not (tmp_path / "x.bin").exists()


@pytest.mark.parametrize("chunk", [1, 7, 1024, 1 << 20])
def test_any_chunk_size_writes_the_same_bytes(tmp_path, serve, chunk):
    serve(body=BODY[:2000])
    dest = tmp_path / "x.bin"
    _download(dest, chunk=chunk)
    assert dest.read_bytes() == BODY[:2000]


@pytest.mark.parametrize(
    ("asked", "cores", "expected"),
    [
        (None, 128, 8),
        (None, 4, 2),
        (None, 1, 1),
        (None, None, 1),
        (3, 128, 3),
        (32, 4, 32),
    ],
)
def test_default_workers_are_capped_but_an_explicit_count_is_kept(
    monkeypatch, asked, cores, expected
):
    monkeypatch.setattr(helpers.os, "cpu_count", lambda: cores)
    assert helpers._download_workers(asked) == expected


def test_awaiting_downloads_raises_the_first_failure():
    def boom():
        msg = "disk full"
        raise OSError(msg)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(lambda: None), pool.submit(boom)]
        with pytest.raises(OSError, match="disk full"):
            helpers._await_downloads(futures)


def test_the_counts_cache_does_not_take_a_part_for_the_file(tmp_path):
    from seqout.counts import SeqoutCounts

    fetched = []

    class Client:
        def download_files(self, urls, out_dir, **_kw):
            fetched.extend(urls)
            for u in urls:
                (out_dir / u.rsplit("/", 1)[-1]).write_bytes(b"whole")

    counts = SeqoutCounts.__new__(SeqoutCounts)
    counts._cache = tmp_path
    counts._client = Client()
    counts.progress = False
    url = (
        "https://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1/suppl/GSE1_counts.txt.gz"
    )
    (tmp_path / "GSE1_counts.txt.gz.part").write_bytes(b"wh")
    from seqout import counts_ftp

    counts_ftp._mark_unavailable("test")
    assert counts._fetch([url])[0].read_bytes() == b"whole"
    assert fetched == [url]


def test_a_retry_keeps_the_bytes_that_arrived(tmp_path, serve):
    server = serve(drops=[2048])
    dest = tmp_path / "x.bin"
    _download(dest, retries=2)
    assert server.requests == [None, "bytes=2048-"]
    assert dest.read_bytes() == BODY


def test_a_decoded_body_is_refetched_whole_after_a_drop(tmp_path, monkeypatch):
    # a Range from the decoded byte count splices the file
    asked = []

    def get(_url, headers=None, **_kw):
        asked.append((headers or {}).get("Range"))
        return _Response(
            BODY,
            headers={"Content-Encoding": "gzip", "Content-Length": "17"},
            fail_after=2048 if len(asked) == 1 else None,
        )

    monkeypatch.setattr(helpers._session, "get", get)
    monkeypatch.setattr(helpers.time, "sleep", lambda _s: None)
    dest = tmp_path / "x.bin"
    _download(dest, retries=2)
    assert asked == [None, None]
    assert dest.read_bytes() == BODY


class _Fixed:
    """Answers every request with the next prepared response."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.asked = []

    def get(self, _url, headers=None, **_kw):
        self.asked.append((headers or {}).get("Range"))
        return self.responses.pop(0)


def test_a_part_longer_than_the_file_is_fetched_again_not_accepted(
    tmp_path, monkeypatch
):
    # left by a size mismatch, or by two urls that share a file name
    server = _Fixed(
        _Response(b"", status=416, headers={"Content-Range": "bytes */100"}),
        _Response(BODY[:100]),
    )
    monkeypatch.setattr(helpers._session, "get", server.get)
    dest = tmp_path / "x.bin"
    _part(dest).write_bytes(b"g" * 150)
    _download(dest, retries=2)
    assert server.asked == ["bytes=150-", None]
    assert dest.read_bytes() == BODY[:100]
    assert not _part(dest).exists()


def test_a_416_that_names_the_same_length_finishes_the_file(tmp_path, monkeypatch):
    server = _Fixed(_Response(b"", status=416, headers={"Content-Range": "bytes */7"}))
    monkeypatch.setattr(helpers._session, "get", server.get)
    dest = tmp_path / "x.bin"
    _part(dest).write_bytes(b"1234567")
    _download(dest)
    assert dest.read_bytes() == b"1234567"


def test_a_416_with_no_length_does_not_finish_a_short_file(tmp_path, monkeypatch):
    # Apache sends 416 with no Content-Range
    server = _Fixed(_Response(b"", status=416), _Response(BODY))
    monkeypatch.setattr(helpers._session, "get", server.get)
    monkeypatch.setattr(helpers, "_remote_size", lambda _url: len(BODY))
    dest = tmp_path / "x.bin"
    _part(dest).write_bytes(BODY[:10])
    _download(dest, retries=2)
    assert dest.read_bytes() == BODY


def test_a_416_with_no_length_anywhere_fetches_the_part_again(tmp_path, monkeypatch):
    # neither the 416 nor a HEAD names a length, so the part proves nothing
    server = _Fixed(_Response(b"", status=416), _Response(BODY))
    monkeypatch.setattr(helpers._session, "get", server.get)
    monkeypatch.setattr(helpers, "_remote_size", lambda _url: None)
    dest = tmp_path / "x.bin"
    _part(dest).write_bytes(BODY[:10])
    _download(dest, retries=2)
    assert server.asked == ["bytes=10-", None]
    assert dest.read_bytes() == BODY
    assert not _part(dest).exists()


def test_a_416_with_no_length_anywhere_keeps_a_file_in_place(tmp_path, monkeypatch):
    server = _Fixed(_Response(b"", status=416))
    monkeypatch.setattr(helpers._session, "get", server.get)
    monkeypatch.setattr(helpers, "_remote_size", lambda _url: None)
    dest = tmp_path / "x.bin"
    dest.write_bytes(BODY)
    _download(dest)
    assert dest.read_bytes() == BODY


def test_a_too_long_file_in_place_is_replaced_whole(tmp_path, monkeypatch):
    server = _Fixed(
        _Response(b"", status=416, headers={"Content-Range": "bytes */100"}),
        _Response(BODY[:100]),
    )
    monkeypatch.setattr(helpers._session, "get", server.get)
    dest = tmp_path / "x.bin"
    dest.write_bytes(b"g" * 150)
    _download(dest, retries=2)
    assert dest.read_bytes() == BODY[:100]


def test_an_encoded_tail_is_not_joined_to_decoded_bytes(tmp_path, monkeypatch):
    # a killed run left decoded bytes, and their count is no offset into the stream
    encoded = {"Content-Encoding": "gzip", "Content-Length": "17"}
    server = _Fixed(
        _Response(BODY[500:], status=206, headers=encoded),
        _Response(BODY, headers=encoded),
    )
    monkeypatch.setattr(helpers._session, "get", server.get)
    dest = tmp_path / "x.bin"
    _part(dest).write_bytes(BODY[:900])
    _download(dest, retries=2)
    assert server.asked == ["bytes=900-", None]
    assert dest.read_bytes() == BODY


def test_a_server_ignoring_range_does_not_write_over_the_file_in_place(
    tmp_path, monkeypatch
):
    # the copy in place stays whole until the new one arrives whole
    server = _Fixed(_Response(BODY, fail_after=1024))
    monkeypatch.setattr(helpers._session, "get", server.get)
    dest = tmp_path / "x.bin"
    dest.write_bytes(BODY)
    with pytest.raises(requests.ConnectionError):
        _download(dest)
    assert dest.read_bytes() == BODY
    assert 0 < _part(dest).stat().st_size < len(BODY)


MD5 = __import__("hashlib").md5(BODY).hexdigest()


@pytest.mark.parametrize("backend", ["api", "parquet"])
def test_download_files_checks_the_md5_it_is_given(serve, tmp_path, backend):
    from seqout.clients.api import SeqoutAPIClient
    from seqout.clients.parquet import SeqoutParquetClient
    from seqout.exception import SeqoutError

    serve()
    client = (
        SeqoutAPIClient()
        if backend == "api"
        else SeqoutParquetClient.__new__(SeqoutParquetClient)
    )
    if backend == "parquet":
        client._num_retries, client._timeout, client._max_wait = 1, 5, 1
    urls = ["https://example.org/a.fastq.gz", "https://example.org/b.fastq.gz"]
    client.download_files(urls, tmp_path, md5s=[MD5.upper(), None], num_workers=1)
    assert (tmp_path / "a.fastq.gz").read_bytes() == BODY

    with pytest.raises(SeqoutError, match=r"checksum mismatch for c\.fastq\.gz"):
        client.download_files(
            ["https://example.org/c.fastq.gz"], tmp_path, md5s=["0" * 32]
        )
    assert not (tmp_path / "c.fastq.gz").exists(), "a corrupt file is not kept"


def test_run_downloads_carry_the_archive_checksums(tmp_path):
    from seqout.clients.api import SeqoutAPIClient
    from seqout.models.api_models import StudyRunsResult, StudyRunsResults

    runs = StudyRunsResults(
        [
            StudyRunsResult(
                run_accession="SRR1",
                experiment_accession="SRX1",
                fastq_ftp="ftp.sra.ebi.ac.uk/vol1/SRR1_1.fastq.gz;ftp.sra.ebi.ac.uk/vol1/SRR1_2.fastq.gz",
                fastq_md5="m1;m2",
            )
        ]
    )
    sq = SeqoutAPIClient()
    seen = {}
    sq._download_many = lambda dest, *_a, **kw: seen.update(dest=dest, **kw)
    sq.download_study_runs_data(runs, tmp_path, "fastq")
    assert list(seen["md5s"].values()) == ["m1", "m2"]
    assert [p.name for p in seen["dest"].values()] == [
        "SRR1_1.fastq.gz",
        "SRR1_2.fastq.gz",
    ]
    assert list(seen["md5s"]) == list(seen["dest"])


def test_md5s_follow_their_url_when_two_spellings_are_one_download(tmp_path):
    from seqout.clients.api import SeqoutAPIClient

    sq = SeqoutAPIClient()
    seen = {}
    sq._download_many = lambda dest, *_a, **kw: seen.update(dest=dest, **kw)
    sq.download_files(
        ["ftp://h/a.fastq.gz", "https://h/a.fastq.gz", "https://h/b.fastq.gz"],
        tmp_path,
        md5s=["m", "m", None],
    )
    assert seen["md5s"] == {"https://h/a.fastq.gz": "m"}
    assert len(seen["dest"]) == 2


@pytest.mark.parametrize(
    ("setting", "on_path", "expected"),
    [
        ("auto", {"aria2c", "axel"}, "aria2c"),
        ("auto", {"axel"}, "axel"),
        ("auto", set(), None),
        ("", {"axel"}, "axel"),
        ("AXEL", {"aria2c", "axel"}, "axel"),
        ("aria2c", {"axel"}, None),
        ("builtin", {"aria2c", "axel"}, None),
    ],
)
def test_the_downloader_is_the_best_one_installed(
    monkeypatch, setting, on_path, expected
):
    monkeypatch.setenv("SEQOUT_DOWNLOADER", setting)
    monkeypatch.setattr(
        helpers.shutil, "which", lambda t: f"/bin/{t}" if t in on_path else None
    )
    assert helpers.external_downloader() == expected


def test_an_unknown_downloader_is_refused(monkeypatch):
    monkeypatch.setenv("SEQOUT_DOWNLOADER", "wget")
    with pytest.raises(ValueError, match="aria2c, axel, builtin"):
        helpers.external_downloader()


def _fake_tool(monkeypatch, tool, fail=(), *, crash=False):
    """Stand in for aria2c or axel: write each file, or leave it unfinished."""
    monkeypatch.setenv("SEQOUT_DOWNLOADER", tool)
    monkeypatch.setattr(helpers.shutil, "which", lambda t: f"/bin/{t}")
    runs = []

    def write(url, path):
        if any(f in url for f in fail):
            path.write_bytes(b"half")
            path.with_name(
                path.name + (".aria2" if tool == "aria2c" else ".st")
            ).touch()
            return False
        path.write_bytes(BODY)
        return True

    def run(cmd):
        runs.append(cmd)
        if tool == "axel":
            out = next(a.split("=", 1)[1] for a in cmd if a.startswith("--output="))
            return 0 if write(cmd[-1], Path(out)) else 1
        opt = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in cmd[1:] if "=" in a}
        lines = Path(opt["--input-file"]).read_text().splitlines()
        left = []
        for url, folder, name in zip(lines[::3], lines[1::3], lines[2::3], strict=True):
            path = Path(folder.split("=", 1)[1]) / name.split("=", 1)[1]
            if not write(url, path):
                left.append(url)
        if not crash:
            Path(opt["--save-session"]).write_text("\n".join(left))
        return 1 if left or crash else 0

    monkeypatch.setattr(helpers, "_run_quietly", run)
    return runs


@pytest.mark.parametrize("tool", ["aria2c", "axel"])
def test_an_accelerator_takes_new_files_and_the_builtin_takes_the_rest(
    tmp_path, monkeypatch, tool
):
    runs = _fake_tool(monkeypatch, tool, fail=["b.gz"])
    (tmp_path / "c.gz").write_bytes(BODY)
    jobs = {f"https://h/{n}.gz": tmp_path / f"{n}.gz" for n in "abc"}
    fetched = []

    def builtin(url, dest):
        fetched.append(url)
        dest.write_bytes(BODY)

    helpers.download_all(
        jobs, builtin, num_workers=4, with_pbar=False, md5s={"https://h/a.gz": MD5}
    )
    # the file already on disk is the builtin's to check, not the tool's to refetch
    assert sorted(fetched) == ["https://h/b.gz", "https://h/c.gz"]
    assert not any("c.gz" in " ".join(map(str, cmd)) for cmd in runs)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.gz", "b.gz", "c.gz"]
    assert (tmp_path / "a.gz").read_bytes() == BODY


def test_connections_are_split_between_the_files_in_flight(tmp_path, monkeypatch):
    runs = _fake_tool(monkeypatch, "aria2c")
    jobs = {f"https://h/{n}.gz": tmp_path / f"{n}.gz" for n in "abcd"}
    helpers.download_all(jobs, None, num_workers=4, with_pbar=False)
    assert "--max-concurrent-downloads=4" in runs[0]
    assert "--max-connection-per-server=2" in runs[0]


def test_a_file_the_accelerator_fetched_is_still_checked(tmp_path, monkeypatch):
    from seqout.exception import SeqoutError

    _fake_tool(monkeypatch, "axel")
    with pytest.raises(SeqoutError, match="checksum mismatch"):
        helpers.download_all(
            {"https://h/a.gz": tmp_path / "a.gz"},
            None,
            num_workers=1,
            with_pbar=False,
            md5s={"https://h/a.gz": "0" * 32},
        )
    assert not (tmp_path / "a.gz").exists()


def test_nothing_is_trusted_when_aria2c_did_not_exit_on_its_own(tmp_path, monkeypatch):
    _fake_tool(monkeypatch, "aria2c", crash=True)
    fetched = []

    def builtin(url, dest):
        fetched.append(url)
        dest.write_bytes(BODY)

    helpers.download_all(
        {"https://h/a.gz": tmp_path / "a.gz"}, builtin, num_workers=1, with_pbar=False
    )
    assert fetched == ["https://h/a.gz"]
    assert [p.name for p in tmp_path.iterdir()] == ["a.gz"]


def test_a_segmented_leftover_without_its_state_file_is_not_resumed(
    tmp_path, monkeypatch
):
    seen = {}
    real = _fake_tool(monkeypatch, "axel")
    stale = tmp_path / "a.gz.axel"
    stale.write_bytes(b"segments, in no order")
    run = helpers._run_quietly

    def spy(cmd):
        seen["stale"] = stale.exists()
        return run(cmd)

    monkeypatch.setattr(helpers, "_run_quietly", spy)
    helpers.download_all(
        {"https://h/a.gz": tmp_path / "a.gz"}, None, num_workers=1, with_pbar=False
    )
    assert seen == {"stale": False}
    assert len(real) == 1
    assert (tmp_path / "a.gz").read_bytes() == BODY


def _archive(tmp_path, target="linux-x86_64", body=b"#!/bin/sh\necho aria2\n"):
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(f"aria2c-{target}/aria2c")
        info.size = len(body)
        tf.addfile(info, io.BytesIO(body))
    return buf.getvalue()


class _Served:
    """A whole file, as the built-in downloader reads one."""

    status_code = 200

    def __init__(self, data):
        self.data = data
        self.headers = {"Content-Length": str(len(data))}

    def raise_for_status(self):
        pass

    def iter_content(self, _chunk_size):
        yield self.data

    def close(self):
        pass


@pytest.fixture
def release(monkeypatch, tmp_path):
    """Serve one archive as the pinned release for a Linux x86_64 machine."""
    import hashlib

    from seqout import aria2

    data = _archive(tmp_path)
    asked = []

    def get(url, **_kw):
        asked.append(url)
        return _Served(data)

    monkeypatch.setattr(helpers._session, "get", get)
    monkeypatch.setattr(aria2.platform, "system", lambda: "Linux")
    monkeypatch.setattr(aria2.platform, "machine", lambda: "x86_64")
    url = aria2._BUILDS["linux-x86_64"][0]
    monkeypatch.setitem(
        aria2._BUILDS, "linux-x86_64", (url, hashlib.sha256(data).hexdigest())
    )
    return asked


def test_install_aria2c_unpacks_a_verified_build_and_is_then_found(
    release, monkeypatch
):
    from seqout import aria2

    assert aria2.aria2c_path() is None
    path = aria2.install_aria2c()
    assert path == aria2.aria2c_path()
    assert path.read_bytes().startswith(b"#!/bin/sh")
    assert release == [
        f"https://github.com/saketkc/aria2/releases/download/{aria2.RELEASE}/aria2c-linux-x86_64.tar.gz"
    ]
    # a second call downloads nothing, but force does
    aria2.install_aria2c()
    assert len(release) == 1
    aria2.install_aria2c(force=True)
    assert len(release) == 2

    # with nothing on PATH, the installed copy is the downloader
    monkeypatch.setenv("SEQOUT_DOWNLOADER", "auto")
    monkeypatch.setattr(helpers.shutil, "which", lambda _t: None)
    assert helpers.external_downloader() == "aria2c"
    assert helpers._tool_path("aria2c") == str(path)
    assert helpers._tool_path("axel") is None


def test_install_aria2c_refuses_an_archive_that_is_not_the_pinned_one(
    release, monkeypatch
):
    from seqout import aria2
    from seqout.exception import SeqoutError

    monkeypatch.setitem(
        aria2._BUILDS, "linux-x86_64", (aria2._BUILDS["linux-x86_64"][0], "0" * 64)
    )
    with pytest.raises(SeqoutError, match="not the pinned one"):
        aria2.install_aria2c()
    assert aria2.aria2c_path() is None
    assert not list(aria2._tools_dir().parent.glob("*"))


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("Linux", "x86_64", "linux-x86_64"),
        ("Linux", "aarch64", "linux-aarch64"),
        ("Darwin", "arm64", "macos-arm64"),
        ("Darwin", "x86_64", "macos-x86_64"),
        ("Windows", "AMD64", "windows-x86_64"),
        ("Windows", "x86", "windows-x86"),
        ("Windows", "ARM64", None),
        ("Linux", "riscv64", None),
    ],
)
def test_the_build_is_picked_for_the_machine(monkeypatch, system, machine, expected):
    from seqout import aria2
    from seqout.exception import SeqoutError

    monkeypatch.setattr(aria2.platform, "system", lambda: system)
    monkeypatch.setattr(aria2.platform, "machine", lambda: machine)
    assert aria2._target() == expected
    if expected is None:
        with pytest.raises(SeqoutError, match="package manager"):
            aria2.install_aria2c()


def test_install_aria2c_on_windows_unpacks_the_zip_to_local_app_data(
    monkeypatch, tmp_path
):
    import hashlib
    import io
    import zipfile

    from seqout import aria2

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("aria2-1.37.0-win-64bit-build1/aria2c.exe", b"MZ fake")
        zf.writestr("aria2-1.37.0-win-64bit-build1/COPYING", b"GPL")
    data = buf.getvalue()

    asked = []
    monkeypatch.setattr(
        helpers._session, "get", lambda url, **_kw: asked.append(url) or _Served(data)
    )
    monkeypatch.setattr(aria2.platform, "system", lambda: "Windows")
    monkeypatch.setattr(aria2.platform, "machine", lambda: "AMD64")
    monkeypatch.delenv("XDG_DATA_HOME")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    url = aria2._BUILDS["windows-x86_64"][0]
    monkeypatch.setitem(
        aria2._BUILDS, "windows-x86_64", (url, hashlib.sha256(data).hexdigest())
    )

    path = aria2.install_aria2c()
    assert asked == [
        "https://github.com/aria2/aria2/releases/download/release-1.37.0/aria2-1.37.0-win-64bit-build1.zip"
    ]
    assert (
        path == tmp_path / "AppData/Local/seqout/tools" / aria2.RELEASE / "aria2c.exe"
    )
    assert path.read_bytes() == b"MZ fake"
    assert aria2.aria2c_path() == path


def test_the_pinned_windows_checksums_are_the_ones_recorded():
    from seqout import aria2

    assert aria2._BUILDS["windows-x86_64"][1].startswith("67d01530")
    assert aria2._BUILDS["windows-x86"][1].startswith("35f6514c")
    assert all(len(sha) == 64 for _, sha in aria2._BUILDS.values())


def test_auto_does_not_install_aria2c_when_turned_off(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("SEQOUT_DOWNLOADER", "auto")
    monkeypatch.setenv("SEQOUT_INSTALL_ARIA2C", "false")
    monkeypatch.setattr(helpers, "_tool_path", lambda _tool: None)
    monkeypatch.setattr(helpers, "_auto_install", lambda: pytest.fail("installed"))
    assert helpers.external_downloader() is None


def test_auto_installs_aria2c_once_when_none_is_there(monkeypatch, tmp_path):
    calls = []
    monkeypatch.undo()
    # or a failure marker in the real data directory holds the install off
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("SEQOUT_DOWNLOADER", "auto")
    monkeypatch.delenv("SEQOUT_INSTALL_ARIA2C", raising=False)
    monkeypatch.setattr(helpers, "_tool_path", lambda _tool: None)
    monkeypatch.setattr("seqout.aria2.install_aria2c", lambda: calls.append(1))
    helpers._auto_install.cache_clear()
    assert helpers.external_downloader() is None
    assert helpers.external_downloader() is None
    assert calls == [1]
    helpers._auto_install.cache_clear()


def test_a_failed_auto_install_is_not_retried_for_a_day(monkeypatch, tmp_path):
    import os

    from seqout import aria2

    calls = []

    def fail():
        calls.append(1)
        msg = "host unreachable"
        raise OSError(msg)

    monkeypatch.undo()
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr("seqout.aria2.install_aria2c", fail)
    for _ in range(2):
        # each pass stands for a new process
        helpers._auto_install.cache_clear()
        helpers._auto_install()
    assert calls == [1]
    marker = aria2._failed_marker()
    assert marker.parent == aria2._tools_dir().parent
    old = marker.stat().st_mtime - aria2._RETRY_AFTER - 1
    os.utime(marker, (old, old))
    helpers._auto_install.cache_clear()
    helpers._auto_install()
    assert calls == [1, 1]
    helpers._auto_install.cache_clear()


def test_builtin_never_installs(monkeypatch):
    monkeypatch.setattr(helpers, "_auto_install", lambda: pytest.fail("installed"))
    assert helpers.external_downloader() is None


def test_overall_progress_counts_bytes_under_any_partial_name(tmp_path):
    done, part, sparse = (tmp_path / n for n in ("a.gz", "b.gz", "c.gz"))
    done.write_bytes(b"x" * 10)
    helpers.part_path(part).write_bytes(b"x" * 4)
    # a segmented download: long, with little of it written
    with (tmp_path / "c.gz.aria2c").open("wb") as fh:
        fh.truncate(1 << 20)
    paths = [done, part, sparse]
    got, total, in_bytes = helpers._progress(paths, [10, 8, 1 << 20])
    assert (total, in_bytes) == (10 + 8 + (1 << 20), True)
    # Windows has no block count, so it reports the full length
    sparse_seen = hasattr(done.stat(), "st_blocks")
    assert 14 <= got < 14 + (1 << 20) + (not sparse_seen)
    # one unknown size: files are counted instead
    assert helpers._progress(paths, [10, None, 5]) == (1, 3, False)


def test_a_refresh_discards_every_partial(tmp_path):
    from seqout.counts import SeqoutCounts

    c = SeqoutCounts("GSE1", cache_dir=tmp_path)
    url = "https://ftp.ncbi.nlm.nih.gov/geo/x/GSM1_a.h5"
    dest = c._path_for(url)
    left = [dest, *helpers.partial_paths(dest)]
    for path in left:
        path.write_bytes(b"old")
    c._fetch_missing = lambda *_a, **_k: None
    c._fetch([url], refresh=True)
    assert not any(p.exists() for p in left)


def test_truncated_transfer_retries_and_resumes_from_flushed_part(
    tmp_path, monkeypatch
):
    """A 200/206 response that ends early under Content-Length retries and resumes."""
    asked = []

    class _ShortResponse(_Response):
        def __init__(self, chunk, full_remaining, status=200):
            super().__init__(
                chunk,
                status=status,
                headers={"Content-Length": str(full_remaining)},
            )

    def get(_url, headers=None, **_kw):
        rng = (headers or {}).get("Range")
        asked.append(rng)
        if rng is None:
            # promises len(BODY) bytes, closes after 2048
            return _ShortResponse(BODY[:2048], len(BODY), status=200)
        start = int(rng.removeprefix("bytes=").rstrip("-"))
        return _Response(BODY[start:], status=206)

    monkeypatch.setattr(helpers._session, "get", get)
    monkeypatch.setattr(helpers.time, "sleep", lambda _s: None)
    dest = tmp_path / "truncated.bin"
    _download(dest, retries=3)
    assert asked == [None, "bytes=2048-"]
    assert dest.read_bytes() == BODY
    assert not _part(dest).exists()


def test_urllib3_protocol_error_mid_stream_retries_and_resumes(tmp_path, monkeypatch):
    """Low-level urllib3/http.client mid-stream drops retry from disk-flushed bytes."""
    import http.client

    import urllib3.exceptions

    asked = []

    class _DropResponse(_Response):
        def iter_content(self, chunk_size):
            yield self._body[:1500]
            err = http.client.IncompleteRead(b"", 100)
            msg = "Connection broken"
            raise urllib3.exceptions.ProtocolError(msg, err)

    def get(_url, headers=None, **_kw):
        rng = (headers or {}).get("Range")
        asked.append(rng)
        if rng is None:
            return _DropResponse(BODY, status=200)
        start = int(rng.removeprefix("bytes=").rstrip("-"))
        return _Response(BODY[start:], status=206)

    monkeypatch.setattr(helpers._session, "get", get)
    monkeypatch.setattr(helpers.time, "sleep", lambda _s: None)
    dest = tmp_path / "proto.bin"
    _download(dest, retries=3)
    assert asked == [None, "bytes=1500-"]
    assert dest.read_bytes() == BODY


_NCBI = "https://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1/suppl/"
_ELSEWHERE = "https://other.example.org/c.gz"


def _stub_accelerator(monkeypatch):
    taken = []

    def accelerate(_tool, jobs, _workers):
        taken.extend(jobs)
        for path in jobs.values():
            path.write_bytes(b"fast")
        return list(jobs)

    monkeypatch.setattr(helpers, "external_downloader", lambda: "aria2c")
    monkeypatch.setattr(helpers, "_accelerate", accelerate)
    return taken


def test_an_accelerator_is_preferred_over_single_stream_ftp(tmp_path, monkeypatch):
    from seqout import counts_ftp

    ftp_calls = []
    monkeypatch.setattr(counts_ftp, "fetch", lambda u, _d: ftp_calls.append(u) or True)
    taken = _stub_accelerator(monkeypatch)
    url = _NCBI + "GSE1_x.tsv.gz"
    helpers.download_all(
        {url: tmp_path / "x"}, lambda *_: None, num_workers=1, with_pbar=False
    )
    assert (tmp_path / "x").read_bytes() == b"fast"
    assert ftp_calls == []
    assert taken == [url]


def test_new_ncbi_files_go_over_ftp_first_and_fall_back_to_https(tmp_path, monkeypatch):
    from seqout import counts_ftp

    tried, fetched = [], []

    def ftp(url, dest):
        tried.append(url)
        if url.endswith("a.gz"):
            dest.write_bytes(b"ftp")
        return url.endswith("a.gz")

    def https(url, dest):
        fetched.append(url)
        dest.write_bytes(b"https")

    monkeypatch.setattr(counts_ftp, "fetch", ftp)
    jobs = {
        _NCBI + "a.gz": tmp_path / "a.gz",
        _NCBI + "b.gz": tmp_path / "b.gz",
        _ELSEWHERE: tmp_path / "c.gz",
        _NCBI + "d.gz": tmp_path / "d.gz",
    }
    # a file already on disk is only checked in place
    (tmp_path / "d.gz").write_bytes(b"have")
    helpers.download_all(jobs, https, num_workers=1, with_pbar=False)
    assert tried == [_NCBI + "a.gz", _NCBI + "b.gz"]
    assert fetched == [_NCBI + "b.gz", _ELSEWHERE, _NCBI + "d.gz"]
    assert (tmp_path / "a.gz").read_bytes() == b"ftp"
    assert (tmp_path / "b.gz").read_bytes() == b"https"


def test_a_socks_proxy_keeps_ncbi_files_from_the_accelerator(tmp_path, monkeypatch):
    from seqout import counts_ftp

    monkeypatch.setenv("SEQOUT_SOCKS_PROXY", "localhost:1080")
    monkeypatch.setattr(counts_ftp, "fetch", lambda _u, d: d.write_bytes(b"ftp") > 0)
    taken = _stub_accelerator(monkeypatch)
    jobs = {_NCBI + "a.gz": tmp_path / "a.gz", _ELSEWHERE: tmp_path / "c.gz"}
    helpers.download_all(jobs, lambda *_: None, num_workers=1, with_pbar=False)
    assert taken == [_ELSEWHERE]
    assert (tmp_path / "a.gz").read_bytes() == b"ftp"


def test_counts_fetch_is_one_call_to_the_client_downloader(tmp_path):
    from seqout.counts import SeqoutCounts

    client_calls = []

    class _Client:
        def fetch_geo_sample_detailed_metadata(self, _a):
            msg = "unused"
            raise AssertionError(msg)

        def download_files(self, urls, out_dir, **kw):
            client_calls.append((list(urls), kw.get("with_pbar")))
            for u in urls:
                (out_dir / u.rsplit("/", 1)[-1]).write_bytes(b"fast")

    c = SeqoutCounts("GSE1", client=_Client(), cache_dir=tmp_path, progress=False)
    url = _NCBI + "GSE1_x.tsv.gz"
    assert c._fetch([url])[0].read_bytes() == b"fast"
    assert client_calls == [([url], False)]


def test_ftp_mid_transfer_drop_reconnects_and_resumes(tmp_path, monkeypatch):
    """A mid-stream FTP drop that wrote bytes to .part reconnects with REST."""
    from seqout import counts_ftp

    monkeypatch.setattr(counts_ftp, "_ftp_blocked", False)
    monkeypatch.setattr(counts_ftp, "_retry_pause", lambda _a: None)
    rests = []

    class _DroppingFTP:
        def __init__(self, attempt):
            self.attempt = attempt

        def size(self, _path):
            return len(BODY)

        def retrbinary(self, _cmd, callback, blocksize=8192, rest=None):
            rests.append(rest)
            start = rest or 0
            if self.attempt == 0:
                callback(BODY[start : start + 3000])
                msg = "FTP data socket reset"
                raise ConnectionResetError(msg)
            for i in range(start, len(BODY), blocksize):
                callback(BODY[i : i + blocksize])

        def quit(self):
            pass

    calls = []

    def connect(_host):
        idx = len(calls)
        calls.append(idx)
        return _DroppingFTP(idx)

    monkeypatch.setattr(counts_ftp, "_connect", connect)
    dest = tmp_path / "resumed.rds.gz"
    assert counts_ftp.fetch("ftp://ftp.ncbi.nlm.nih.gov/geo/x/resumed.rds.gz", dest)
    assert rests == [None, 3000]
    assert dest.read_bytes() == BODY
    assert not _part(dest).exists()


def test_aria2c_retries_ftp_urls_over_https_when_ftp_fails(tmp_path, monkeypatch):
    """When aria2c fails on ftp:// (e.g. blocked port 21), it retries over https://."""
    monkeypatch.setenv("SEQOUT_DOWNLOADER", "aria2c")
    monkeypatch.setattr(helpers.shutil, "which", lambda t: f"/bin/{t}")
    seen_inputs = []

    def run(cmd):
        opt = {a.split("=", 1)[0]: a.split("=", 1)[1] for a in cmd[1:] if "=" in a}
        lines = Path(opt["--input-file"]).read_text().splitlines()
        urls = lines[::3]
        seen_inputs.append(urls)
        left = []
        for url, folder, name in zip(lines[::3], lines[1::3], lines[2::3], strict=True):
            path = Path(folder.split("=", 1)[1]) / name.split("=", 1)[1]
            if url.startswith("ftp://"):
                left.append(url)
            else:
                path.write_bytes(BODY)
        Path(opt["--save-session"]).write_text("\n".join(left))
        return 1 if left else 0

    monkeypatch.setattr(helpers, "_run_quietly", run)
    dest = tmp_path / "a.gz"
    helpers.download_all(
        {"ftp://ftp.ncbi.nlm.nih.gov/geo/x/a.gz": dest},
        None,
        num_workers=1,
        with_pbar=False,
    )
    assert seen_inputs == [
        ["ftp://ftp.ncbi.nlm.nih.gov/geo/x/a.gz"],
        ["https://ftp.ncbi.nlm.nih.gov/geo/x/a.gz"],
    ]
    assert dest.read_bytes() == BODY


def test_default_progress_is_enabled_and_suppressible_on_client_and_cli(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from seqout.cli.cli import main
    from seqout.clients.api import SeqoutAPIClient

    sq = SeqoutAPIClient()
    seen = []
    sq._download_many = lambda *_a, **kw: seen.append(kw["with_pbar"])
    sq.download_files(["https://example.org/a.gz"], tmp_path)
    sq.download_files(["https://example.org/b.gz"], tmp_path, with_pbar=False)
    assert seen == [True, False]

    # per-file bars are off under overall_progress
    import tqdm.auto as tqdm_mod

    pbar_flags = []
    orig_tqdm = tqdm_mod.tqdm

    def spy_tqdm(*a, **kw):
        pbar_flags.append(bool(kw.get("disable")))
        return orig_tqdm(*a, **kw)

    monkeypatch.setattr(tqdm_mod, "tqdm", spy_tqdm)
    monkeypatch.setattr(
        helpers._session, "get", lambda *_a, **_kw: _Response(BODY[:512])
    )
    with helpers.overall_progress(
        {"https://example.org/inner.bin": tmp_path / "inner.bin"}, show=True
    ):
        helpers._download_file(
            "https://example.org/inner.bin",
            tmp_path / "inner.bin",
            chunk_size=256,
            num_retries=1,
            timeout=5,
            max_wait=1,
            with_pbar=True,
        )
    # the first tqdm is the overall bar, and the inner one is disabled
    assert pbar_flags == [False, True]

    # CLI --quiet / --no-progress suppresses with_pbar
    cli_seen = {}

    class _FakeBackend:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def fetch_project_metadata(self, _acc):
            return SimpleNamespace(supplementary_data=["https://example.org/a.gz"])

        def download_project_supplementary_data(self, _meta, _out, **kw):
            cli_seen["with_pbar"] = kw.get("with_pbar")

    monkeypatch.setattr("seqout.cli.cli._open_backend", lambda **_kw: _FakeBackend())
    monkeypatch.setattr(
        "sys.argv",
        ["seqout", "download", "GSE1", "--supplementary", "-o", str(tmp_path), "-q"],
    )
    main()
    assert cli_seen["with_pbar"] is False


@pytest.mark.network
def test_live_aria2c_auto_install_and_download_real_geo_file(tmp_path, monkeypatch):
    """Auto-installs aria2c on first use and downloads a real GEO file."""
    from seqout import SeqoutCounts, aria2

    # Undo conftest's builtin-only override but keep XDG_DATA_HOME isolated
    monkeypatch.undo()
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    monkeypatch.setenv("SEQOUT_DOWNLOADER", "auto")
    monkeypatch.delenv("SEQOUT_INSTALL_ARIA2C", raising=False)
    monkeypatch.setattr(helpers.shutil, "which", lambda _t: None)
    helpers._auto_install.cache_clear()
    try:
        dl = helpers.external_downloader()
        assert dl == "aria2c"
        assert aria2.aria2c_path() is not None
        assert aria2.aria2c_path().exists()

        cache = tmp_path / "cache"
        with SeqoutCounts(gsm="GSM9700414", cache_dir=cache, progress=False) as c:
            m = c.matrix()
        assert m.fmt == "rcc"
        assert m.shape[0] == 1
        assert m.shape[1] > 100
    finally:
        helpers._auto_install.cache_clear()


def test_pool_workers_see_the_overall_bar(tmp_path):
    seen = []
    jobs = {f"https://example.org/{n}.gz": tmp_path / f"{n}.gz" for n in "ab"}

    def fetch(_url, dest):
        seen.append(helpers._progress_shown.get())
        dest.write_bytes(BODY)

    helpers.download_all(jobs, fetch, num_workers=2, with_pbar=True)
    assert seen == [True, True]
