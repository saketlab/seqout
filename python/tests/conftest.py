"""Shared pytest fixtures for offline API-client tests."""

from __future__ import annotations

import pytest

from seqout.clients.api import SeqoutAPIClient


@pytest.fixture
def mock_paginated_client():
    """Return `(client, seen)`. The client replays canned pages. `seen` logs params."""

    def make(pages: list[dict]) -> tuple[SeqoutAPIClient, list[dict]]:
        sq = SeqoutAPIClient()
        seen: list[dict] = []

        def fake(url, params, response_model):
            seen.append(params)
            return response_model.model_validate(pages[len(seen) - 1])

        sq._sender = fake
        return sq, seen

    return make


@pytest.fixture(autouse=True)
def _builtin_downloader(monkeypatch, tmp_path_factory):
    """Keep an aria2c or axel on the developer's machine out of the mocked downloads."""
    monkeypatch.setenv("SEQOUT_DOWNLOADER", "builtin")
    # no test installs software
    monkeypatch.setattr("seqout.helpers._auto_install", lambda: None)
    # nor opens an FTP connection: a test of FTP unblocks it for itself
    monkeypatch.setattr("seqout.counts_ftp._ftp_blocked", True)
    # nor asks a server how long a file is
    monkeypatch.setattr("seqout.helpers._remote_size", lambda _url: None)
    # nor one that install_aria2c() put in the real data directory
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path_factory.mktemp("data")))
