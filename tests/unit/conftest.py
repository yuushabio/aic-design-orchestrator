from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import uvicorn

from aicdo.api import create_app
from aicdo.backends.registry import BackendRegistry
from tests.conftest import make_engine


@contextmanager
def run_server(root: Path, registry: BackendRegistry, token: str | None = None) -> Iterator[str]:
    """Serve a fake-backend app with uvicorn in a background thread; yields the base URL."""
    app = create_app(make_engine(root, registry), token=token)
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", ws="websockets-sansio")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started:
        if time.time() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def live_server(tmp_path: Path, registry: BackendRegistry) -> Iterator[str]:
    with run_server(tmp_path / "srv", registry) as url:
        yield url


@pytest.fixture
def live_server_token(tmp_path: Path, registry: BackendRegistry) -> Iterator[str]:
    with run_server(tmp_path / "srv", registry, token="s3cret") as url:
        yield url
