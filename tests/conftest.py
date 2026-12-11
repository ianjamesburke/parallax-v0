"""Suite-wide safety rail: unit tests must never make real HTTP calls."""
from __future__ import annotations

import logging
import os

import httpx
import httpx._api
import pytest

if os.environ.get("PARALLAX_LIVE_TESTS") != "1":
    # Cached whisper models load from disk; a hub lookup over the network can hang a run.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")


def pytest_configure(config):
    config.addinivalue_line("markers", "live: real provider call (spends money); runs only with PARALLAX_LIVE_TESTS=1")


def pytest_collection_modifyitems(config, items):
    """Live tests run only when PARALLAX_LIVE_TESTS=1, regardless of OPENROUTER_API_KEY in the env."""
    if os.environ.get("PARALLAX_LIVE_TESTS") == "1":
        return
    skip = pytest.mark.skip(reason="live provider test; set PARALLAX_LIVE_TESTS=1 (and a real OPENROUTER_API_KEY) to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _restore_parallax_logger():
    """`cli.main` reconfigures the parallax logger (propagate=False), which blinds caplog in every later test."""
    logger = logging.getLogger("parallax")
    propagate, level, handlers = logger.propagate, logger.level, list(logger.handlers)
    yield
    logger.propagate, logger.handlers[:] = propagate, handlers
    logger.setLevel(level)


@pytest.fixture(autouse=True)
def _block_live_http(monkeypatch):
    """Fail closed unless a deliberately live test opts in.

    Individual request-shape tests replace ``httpx.post``/``get`` with local
    fakes, so this guard remains out of their way while catching omissions.
    """
    if os.environ.get("PARALLAX_LIVE_TESTS") == "1":
        return

    def blocked(*args, **kwargs):
        pytest.fail("real HTTP request attempted; mock it or set PARALLAX_LIVE_TESTS=1")

    monkeypatch.setattr(httpx, "request", blocked)
    monkeypatch.setattr(httpx, "stream", blocked)
    # Module-level convenience functions (`httpx.post`, etc.) resolve these
    # globals in `httpx._api`, not through the package attributes above.
    monkeypatch.setattr(httpx._api, "request", blocked)
    monkeypatch.setattr(httpx._api, "stream", blocked)
    monkeypatch.setattr(httpx.Client, "request", blocked)
    monkeypatch.setattr(httpx.AsyncClient, "request", blocked)

    # `requests` (huggingface_hub model downloads) must fail fast, not hang on a socket.
    try:
        import requests
    except ImportError:
        return

    def blocked_requests(*args, **kwargs):
        raise requests.ConnectionError("network blocked in tests; mock it or set PARALLAX_LIVE_TESTS=1")

    monkeypatch.setattr(requests.Session, "send", blocked_requests)
