from __future__ import annotations

import asyncio
import hashlib
import importlib
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import duckdb
import pytest

from assquack import AssquackConfig, IngestionConfig, RetentionPolicy, asset
from assquack._storage.fragment_writer import fragment_run_directory
from database_helpers import inspect_database

run_module = importlib.import_module("assquack._run")


@pytest.fixture
def run_clock(monkeypatch: pytest.MonkeyPatch) -> Mock:
    clock = Mock()
    clock.now.return_value = datetime(2026, 10, 22, 1, 2, 3, 456789, tzinfo=UTC)
    monkeypatch.setattr(run_module, "datetime", clock)
    return clock


def test_run_identity_matches_known_md5_digest(tmp_path: Path, run_clock: Mock) -> None:
    from dataclasses import replace

    from assquack._run import AssquackRun

    @asset("main.orders")
    def orders():
        return [{"id": 1}]

    run = AssquackRun(
        orders.request(
            (),
            {},
            config=AssquackConfig(
                retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
            ),
        )
    )
    run.request = replace(run.request, request_id="asset-123")
    run.identify()
    # MD5 of UTF-8 "asset-123:2026-10-22T01:02:03.456789+00:00".
    assert run.id == "2b812ea6c821142e72d6945037880048"


def test_run_identity_matches_persisted_runtime_and_fragments(
    tmp_path: Path, run_clock: Mock
) -> None:
    @asset(table="main.orders")
    async def orders() -> list[dict[str, int]]:
        return [{"id": 1}]

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1),
        home=tmp_path / "first",
        attachment_name=(tmp_path / "first").name,
    )
    first = asyncio.run(orders(assquack_config=config))
    first_manifest = first.manifest
    repeated = asyncio.run(
        orders(
            assquack_config=AssquackConfig(
                retention=RetentionPolicy(successful_fragment_runs=1),
                home=tmp_path / "repeat",
                attachment_name=(tmp_path / "repeat").name,
            )
        )
    )
    repeated_manifest = repeated.manifest
    assert repeated_manifest.run_id == first_manifest.run_id
    assert repeated_manifest.request_id == first_manifest.request_id
    assert (
        first_manifest.run_id
        == hashlib.md5(
            f"{first_manifest.request_id}:2026-10-22T01:02:03.456789+00:00".encode()
        ).hexdigest()
    )
    assert re.fullmatch(r"[0-9a-f]{32}", first_manifest.run_id)
    run_clock.now.assert_called_with(UTC)

    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT run_id, request_id, runtime = ? FROM assquack_meta.runs",
            [run_clock.now.return_value],
        ).fetchall() == [(first_manifest.run_id, first_manifest.request_id, True)]
        assert connection.execute("SELECT _qa_run_id FROM main.orders").fetchall() == [
            (first_manifest.run_id,)
        ]

    directory = fragment_run_directory(
        config.resolved_fragment_directory,
        "main.orders",
        first_manifest.request_id,
        first_manifest.run_id,
    )
    assert (directory / "_COMPLETE").exists()
    assert (directory / "fragment=000000.ndjson").read_text() == '{"id":1}\n'

    run_clock.now.return_value += timedelta(microseconds=1)
    later = asyncio.run(orders(assquack_config=config))
    later_manifest = later.manifest
    assert (
        later_manifest.run_id
        == hashlib.md5(
            f"{first_manifest.request_id}:2026-10-22T01:02:03.456790+00:00".encode()
        ).hexdigest()
    )
    assert later_manifest.run_id != first_manifest.run_id

    @asset(table="main.other_orders")
    async def other_orders() -> list[dict[str, int]]:
        return [{"id": 1}]

    other = asyncio.run(other_orders(assquack_config=config))
    other_manifest = other.manifest
    assert other_manifest.request_id != later_manifest.request_id
    assert other_manifest.run_id != later_manifest.run_id


@pytest.mark.parametrize("failed", [False, True])
def test_duplicate_identity_preserves_existing_run(
    tmp_path: Path, run_clock: Mock, failed: bool
) -> None:
    calls = 0

    @asset(table="main.orders")
    async def orders() -> list[dict[str, int]]:
        nonlocal calls
        calls += 1
        if failed:
            raise RuntimeError("synthetic failure")
        return [{"id": calls}]

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    if failed:
        with pytest.raises(RuntimeError, match="synthetic failure"):
            asyncio.run(orders(assquack_config=config))
    else:
        asyncio.run(orders(assquack_config=config))

    with inspect_database(config) as connection:
        original = connection.execute(
            "SELECT run_id, to_json(r) FROM assquack_meta.runs AS r"
        ).fetchall()
    files = {
        path: path.read_bytes()
        for path in config.resolved_fragment_directory.rglob("*")
        if path.is_file()
    }
    with pytest.raises(duckdb.ConstraintException):
        asyncio.run(orders(assquack_config=config))
    assert calls == 1
    assert files == {
        path: path.read_bytes()
        for path in config.resolved_fragment_directory.rglob("*")
        if path.is_file()
    }
    with inspect_database(config) as connection:
        assert (
            connection.execute(
                "SELECT run_id, to_json(r) FROM assquack_meta.runs AS r"
            ).fetchall()
            == original
        )
        if not failed:
            assert connection.execute("SELECT id FROM main.orders").fetchall() == [(1,)]

    if not failed:
        run_clock.now.return_value += timedelta(microseconds=1)
        cached = asyncio.run(orders.cache_first()(assquack_config=config))
        cached_manifest = cached.manifest
        assert cached.cached
        assert cached_manifest.run_id == original[0][0]
        assert calls == 1

    run_clock.now.return_value += timedelta(microseconds=1)
    failed = False
    recovered = asyncio.run(orders(assquack_config=config))
    recovered_manifest = recovered.manifest
    assert recovered_manifest.run_id != original[0][0]
    assert calls == 2


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("custom_root", [False, True])
def test_matching_runs_in_separate_databases_have_isolated_fragments(
    tmp_path: Path, run_clock: Mock, failed: bool, custom_root: bool
) -> None:
    calls = 0

    @asset(table="main.orders")
    async def orders() -> list[dict[str, int]]:
        nonlocal calls
        calls += 1
        if failed and calls == 2:
            raise RuntimeError("synthetic failure")
        return [{"id": calls}]

    fragment_root = tmp_path / "shared" if custom_root else None
    first_config = AssquackConfig(
        database_path=tmp_path / "current.duckdb",
        ingestion=IngestionConfig(fragment_directory=fragment_root),
        attachment_name="current",
        retention=RetentionPolicy(successful_fragment_runs=1),
    )
    second_config = AssquackConfig(
        database_path=tmp_path / "candidate.duckdb",
        ingestion=IngestionConfig(fragment_directory=fragment_root),
        attachment_name="candidate",
        retention=RetentionPolicy(successful_fragment_runs=0, failed_fragment_runs=0),
    )
    first = asyncio.run(orders(assquack_config=first_config))
    first_directory = first.incoming_artifact.directory
    assert first_directory is not None
    files = {path.name: path.read_bytes() for path in first_directory.iterdir()}

    # Equal timestamps exercise path isolation, not real-clock collision frequency.
    if failed:
        with pytest.raises(RuntimeError, match="synthetic failure"):
            asyncio.run(orders(assquack_config=second_config))
    else:
        second = asyncio.run(orders(assquack_config=second_config))
        assert second.run_id == first.run_id
        assert second.manifest.request_id == first.manifest.request_id
    assert calls == 2
    assert (
        first_config.ingestion.fragment_directory
        == second_config.ingestion.fragment_directory
    )
    assert first_config.database_id != second_config.database_id
    assert files == {path.name: path.read_bytes() for path in first_directory.iterdir()}
    second_directory = fragment_run_directory(
        second_config.resolved_fragment_directory,
        "main.orders",
        first.manifest.request_id,
        first.run_id,
    )
    assert not second_directory.exists()
    with inspect_database(second_config) as connection:
        assert connection.execute(
            "SELECT run_id FROM assquack_meta.runs"
        ).fetchall() == [(first.run_id,)]
