from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from threading import Event, Thread

import pytest

from assquack import AssquackConfig, asset
from assquack._storage.database import CONNECTION_LOCK, database_operation
from assquack._storage.fragment_writer import NDJSONFragmentWriter
from assquack._store import AssquackStore
from database_helpers import inspect_database


def test_cache_hit_logs_skip_without_running_producer(tmp_path, caplog):
    config = AssquackConfig(home=tmp_path, exports=None)
    calls = 0

    @asset("main.logged_snapshot")
    def snapshot():
        nonlocal calls
        calls += 1
        return [{"id": 1}]

    caplog.set_level(logging.INFO, logger="assquack")
    first = asyncio.run(snapshot(assquack_config=config))
    first_manifest = first.manifest
    caplog.clear()
    cached = asyncio.run(snapshot.cache_first()(assquack_config=config))

    assert cached.cached and calls == 1
    hit = next(message for message in caplog.messages if "Cache hit:" in message)
    assert "skipping materialization" in hit
    assert f"publication={first_manifest.run_id}" in hit
    assert f"run={first_manifest.run_id}" not in hit
    assert 'table="assquack"."main"."logged_snapshot"' in hit
    assert not any("Stage materialize started" in m for m in caplog.messages)
    assert "Run completed" in caplog.messages[-1]


@pytest.mark.parametrize("reason", ["missing", "identity", "expired", "table"])
def test_cache_miss_reason_matches_actual_decision(tmp_path, caplog, reason):
    config = AssquackConfig(home=tmp_path, exports=None)

    @asset("main.logged_snapshot")
    def snapshot(value=1):
        return [{"id": value}]

    if reason != "missing":
        asyncio.run(snapshot(assquack_config=config))
    if reason == "table":
        with inspect_database(config) as db:
            db.execute("DROP TABLE main.logged_snapshot")

    caplog.set_level(logging.DEBUG, logger="assquack")
    cached_asset = snapshot.cache_first(
        expiration=timedelta(0) if reason == "expired" else None
    )
    result = asyncio.run(
        cached_asset(2 if reason == "identity" else 1, assquack_config=config)
    )
    expected = {
        "missing": "no current publication",
        "identity": "current publication belongs to another request identity",
        "expired": "publication expired",
        "table": "published table is missing",
    }[reason]
    assert not result.cached
    assert any(f"Cache miss: {expected}" in m for m in caplog.messages)
    assert any("Publication committed: rows=1" in m for m in caplog.messages)


def test_failed_publication_has_no_success_log(tmp_path, caplog, monkeypatch):
    config = AssquackConfig(home=tmp_path, exports=None)
    failure = RuntimeError("synthetic publication failure")

    @asset("main.logged_snapshot")
    def snapshot():
        return [{"id": 1}]

    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(AssquackStore, "mark_run_successful", fail)
    caplog.set_level(logging.INFO, logger="assquack")
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(snapshot(assquack_config=config))

    assert raised.value is failure
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "publish failed" in errors[0].getMessage()
    assert "table=" in errors[0].getMessage()
    assert errors[0].exc_info is not None
    assert not any("Publication committed" in m for m in caplog.messages)
    assert not any("Stage publish completed" in m for m in caplog.messages)
    assert not any("Run completed" in m for m in caplog.messages)


def test_exports_log_completed_then_skipped_without_payloads(tmp_path, caplog):
    config = AssquackConfig(home=tmp_path, exports=str(tmp_path / "private-output"))
    sensitive_value = "synthetic-sensitive-value"

    @asset("main.logged_snapshot", export="private-name.parquet")
    def snapshot(secret):
        return [{"value": secret}]

    caplog.set_level(logging.DEBUG, logger="assquack")
    first = asyncio.run(snapshot(sensitive_value, assquack_config=config))
    first_manifest = first.manifest
    messages = caplog.messages.copy()
    assert any("Export 1/1 started" in m for m in messages)
    assert any("Export 1/1 completed" in m for m in messages)
    assert any("Fragment completed" in m for m in messages)
    caplog.clear()
    asyncio.run(snapshot.cache_first()(sensitive_value, assquack_config=config))
    assert any("Export 1/1 skipped (recorded)" in m for m in caplog.messages)
    assert not any("Export 1/1 started" in m for m in caplog.messages)
    assert any(f"publication={first_manifest.run_id}" in m for m in caplog.messages)
    for message in messages + caplog.messages:
        assert sensitive_value not in message
        assert "private-output" not in message
        assert "private-name" not in message


def test_partial_fragment_does_not_log_completion(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="assquack")
    writer = NDJSONFragmentWriter(
        tmp_path / "fragments", target_bytes=1000, run_id="test"
    )
    writer.write_rows({"id": 1})
    writer.abort()
    assert not any("Fragment completed" in m for m in caplog.messages)


@pytest.mark.parametrize("initialized_store", [False, True])
def test_contended_database_operation_logs_wait_and_releases_on_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, initialized_store: bool
):
    config = AssquackConfig(home=tmp_path, exports=None)
    store = AssquackStore(config) if initialized_store else None

    def operation():
        return store.connection() if store is not None else database_operation(config)

    locked = Event()
    release = Event()
    waiting = Event()

    class WaitHandler(logging.Handler):
        def emit(self, record):
            if "Waiting for shared database lock" in record.getMessage():
                waiting.set()
                release.set()

    def hold_lock():
        with CONNECTION_LOCK:
            locked.set()
            release.wait(timeout=5)

    handler = WaitHandler()
    logger = logging.getLogger("assquack._storage.database")
    logger.addHandler(handler)
    caplog.set_level(logging.INFO, logger="assquack")
    holder = Thread(target=hold_lock)
    holder.start()
    try:
        assert locked.wait(timeout=5)
        with (
            pytest.raises(ValueError, match="test failure"),
            operation(),
            operation(),
        ):
            raise ValueError("test failure")
        assert waiting.is_set()
        assert any("lock acquired after" in m for m in caplog.messages)
    finally:
        release.set()
        holder.join(timeout=5)
        logger.removeHandler(handler)

    # A separate thread can acquire the lock after the failing nested operation.
    acquired = Event()

    def check_released():
        with CONNECTION_LOCK:
            acquired.set()

    checker = Thread(target=check_released, daemon=True)
    checker.start()
    assert acquired.wait(timeout=5)
    checker.join(timeout=5)
