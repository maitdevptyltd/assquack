from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import duckdb
import pytest

from assquack import AssquackConfig, IngestionConfig, RetentionPolicy, asset
from assquack._storage.fragment_writer import fragment_run_directory
from assquack._storage.retention import prune_fragments
from assquack._storage.tables import TableReference
from assquack._store import AssquackStore
from database_helpers import inspect_database

materialize_module = importlib.import_module("assquack._pipeline.materialize")
run_module = importlib.import_module("assquack._run")


def test_retention_preserves_success_and_three_failures_then_retries_fresh(
    tmp_path: Path,
) -> None:
    fail = False
    calls = 0

    @asset(table="main.retained", name="source")
    async def source() -> AsyncIterator[list[dict[str, int]]]:
        nonlocal calls
        calls += 1
        yield [{"id": calls}]
        if fail:
            raise RuntimeError("extraction failed")

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1),
        home=tmp_path / "database",
        ingestion=IngestionConfig(
            fragment_directory=tmp_path / "configured-fragments",
            fragment_target_mb=0.000001,
        ),
    )
    first = asyncio.run(source(assquack_config=config))
    first_manifest = first.manifest
    latest = asyncio.run(source(assquack_config=config))
    latest_manifest = latest.manifest
    root = config.resolved_fragment_directory
    assert not fragment_run_directory(
        root, "source", first_manifest.request_id, first_manifest.run_id
    ).exists()

    fail = True
    for _ in range(5):
        with pytest.raises(RuntimeError, match="extraction failed"):
            asyncio.run(source(assquack_config=config))

    with inspect_database(config) as connection:
        failures = connection.execute(
            "SELECT run_id FROM assquack_meta.runs "
            "WHERE materialized_at IS NULL AND contains(CAST(pipeline_status "
            "AS VARCHAR), 'failed') ORDER BY runtime DESC"
        ).fetchall()
        assert connection.execute(
            "SELECT id, _qa_run_id FROM main.retained"
        ).fetchall() == [(2, latest_manifest.run_id)]
        assert connection.execute(
            "SELECT count(*) FROM assquack_meta.runs"
        ).fetchone() == (7,)
    assert len(failures) == 5
    for index, (run_id,) in enumerate(failures):
        assert fragment_run_directory(
            root, "source", first_manifest.request_id, run_id
        ).exists() == (index < 3)
    assert fragment_run_directory(
        root, "source", latest_manifest.request_id, latest_manifest.run_id
    ).exists()

    cached = asyncio.run(source.cache_first()(assquack_config=config))
    cached_manifest = cached.manifest
    assert cached.cached and cached_manifest.run_id == latest_manifest.run_id
    assert calls == 7

    fail = False
    recovered = asyncio.run(source(assquack_config=config))
    recovered_manifest = recovered.manifest
    assert recovered_manifest.run_id not in {row[0] for row in failures}
    assert not fragment_run_directory(
        root, "source", latest_manifest.request_id, latest_manifest.run_id
    ).exists()
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT id, _qa_run_id FROM main.retained"
        ).fetchall() == [(8, recovered_manifest.run_id)]


def test_parameterized_table_names_have_separate_retention(tmp_path: Path) -> None:
    @asset(table="main.orders_{region}")
    def orders(region: str):
        return [{"region": region}]

    config = AssquackConfig(
        home=tmp_path, retention=RetentionPolicy(successful_fragment_runs=1)
    )
    west = asyncio.run(orders("west", assquack_config=config))
    east = asyncio.run(orders("east", assquack_config=config))
    latest = asyncio.run(orders("east", assquack_config=config))
    assert (
        west.manifest.request_id
        != east.manifest.request_id
        == latest.manifest.request_id
    )
    root = config.resolved_fragment_directory
    assert fragment_run_directory(
        root, "main.orders_west", west.manifest.request_id, west.run_id
    ).exists()
    assert not fragment_run_directory(
        root, "main.orders_east", east.manifest.request_id, east.run_id
    ).exists()
    assert fragment_run_directory(
        root, "main.orders_east", latest.manifest.request_id, latest.run_id
    ).exists()


def seed_run(
    connection: duckdb.DuckDBPyConnection,
    root: Path,
    run_id: str,
    status: str,
    day: int,
    *,
    request_id: str = "a" * 32,
    table: str | None = None,
) -> Path:
    from assquack._run import initial_pipeline_status

    timestamp = datetime(2026, 1, day, tzinfo=UTC)
    table = table or ("other" if request_id == "b" * 32 else "orders")
    existing = connection.execute(
        "SELECT asset_id, asset_name FROM assquack_meta.assets WHERE "
        "schema_name='main' AND table_name=?",
        [table],
    ).fetchone()
    asset_id, asset_name = existing or (hashlib.md5(table.encode()).hexdigest(), table)
    snapshot = json.dumps({"ingestion": {"fragment_directory": str(root.resolve())}})
    connection.execute(
        "INSERT INTO assquack_meta.assets (asset_id, asset_name, schema_name,"
        " table_name, config) VALUES (?, ?, 'main', ?, ?) ON CONFLICT DO "
        "NOTHING",
        [asset_id, asset_name, table, snapshot],
    )
    connection.execute(
        "INSERT INTO assquack_meta.requests (request_id, asset_id, "
        "operation_name, materialization_mode) VALUES (?, ?, 'orders', "
        "'replace') ON CONFLICT DO NOTHING",
        [request_id, asset_id],
    )
    stages = initial_pipeline_status()
    for stage in stages:
        stages[stage]["status"] = "success" if status == "success" else "skipped"
    if status == "failed":
        stages["materialize"] = {
            "status": "failed",
            "error_type": "RuntimeError",
            "error_message": "synthetic failure",
        }
        stages["cleanup"] = {"status": "success"}
    elif status == "running":
        stages["materialize"] = {"status": "running"}
        stages["cleanup"] = {"status": "unstarted"}
    connection.execute(
        "INSERT INTO assquack_meta.runs (run_id, request_id, asset_id, "
        "runtime, materialized_at, config, pipeline_status) VALUES (?, ?, ?, "
        "?, ?, ?, ?)",
        [
            run_id,
            request_id,
            asset_id,
            timestamp,
            timestamp if status == "success" else None,
            snapshot,
            json.dumps(stages),
        ],
    )
    directory = fragment_run_directory(root, asset_name, request_id, run_id)
    directory.mkdir(parents=True)
    (directory / "fragment=000000.partial").write_text("evidence", encoding="utf-8")
    return directory


def test_catalog_chronology_and_identity_preserve_running_unknown_and_history(
    tmp_path: Path,
) -> None:
    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    root = config.resolved_fragment_directory
    with inspect_database(config, bootstrap=True) as connection:
        old_success = seed_run(connection, root, "f" * 32, "success", 1)
        latest_success = seed_run(connection, root, "0" * 32, "success", 2)
        old_failure = seed_run(connection, root, "e" * 32, "failed", 3)
        retained = [
            seed_run(connection, root, str(day) * 32, "failed", day)
            for day in (4, 5, 6)
        ]
        running = seed_run(connection, root, "a" * 32, "running", 1)
        other = seed_run(connection, root, "b" * 32, "success", 1, request_id="b" * 32)
        orphan = fragment_run_directory(root, "orders", "a" * 32, "c" * 32)
        orphan.mkdir()
        (orphan / "fragment=000000.ndjson").write_text("orphan", encoding="utf-8")
        before = connection.execute(
            "SELECT to_json(r) FROM (SELECT * FROM assquack_meta.runs) "
            "r ORDER BY run_id"
        ).fetchall()

        prune_fragments(
            AssquackStore(config),
            TableReference("main", "orders"),
            config.retention,
        )

        assert not old_success.exists()
        assert not old_failure.exists()
        assert all(
            path.exists()
            for path in [latest_success, *retained, running, other, orphan]
        )
        assert (
            connection.execute(
                "SELECT to_json(r) FROM (SELECT * FROM assquack_meta.runs) "
                "r ORDER BY run_id"
            ).fetchall()
            == before
        )


@pytest.mark.parametrize("redirect", ["root", "asset", "request_id", "run", "child"])
def test_retention_rejects_redirected_directories(
    tmp_path: Path, redirect: str
) -> None:
    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    root = config.resolved_fragment_directory
    with inspect_database(config, bootstrap=True) as connection:
        old = seed_run(connection, root, "a" * 32, "success", 1)
        seed_run(connection, root, "b" * 32, "success", 2)
        link = {
            "root": root,
            "asset": old.parent.parent,
            "request_id": old.parent,
            "run": old,
            "child": old / "nested",
        }[redirect]
        target = tmp_path / "outside-fragment-root"
        if redirect == "child":
            target.mkdir()
            (target / "fragment=000000.partial").write_text("outside", encoding="utf-8")
        else:
            link.rename(target)
        before = {
            p.relative_to(target): p.read_bytes()
            for p in target.rglob("*")
            if p.is_file()
        }
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)

        with pytest.raises(ValueError):
            prune_fragments(
                AssquackStore(config),
                TableReference("main", "orders"),
                config.retention,
            )

        assert link.exists()
        assert {
            p.relative_to(target): p.read_bytes()
            for p in target.rglob("*")
            if p.is_file()
        } == before


@pytest.mark.parametrize("unexpected", ["notes.txt", "subdirectory"])
def test_unknown_content_prevents_partial_deletion(
    tmp_path: Path, unexpected: str
) -> None:
    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    root = config.resolved_fragment_directory
    with inspect_database(config, bootstrap=True) as connection:
        old = seed_run(connection, root, "a" * 32, "success", 1)
        seed_run(connection, root, "b" * 32, "success", 2)
        extra = old / unexpected
        if unexpected == "subdirectory":
            extra.mkdir()
        else:
            extra.write_text("unknown", encoding="utf-8")
        with pytest.raises(ValueError):
            prune_fragments(
                AssquackStore(config),
                TableReference("main", "orders"),
                config.retention,
            )
        assert extra.exists()
        assert (old / "fragment=000000.partial").read_text() == "evidence"


@pytest.mark.parametrize("fail", [False, True])
def test_cleanup_error_does_not_change_publication_or_hide_source_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fail: bool,
) -> None:
    should_fail = False

    @asset(table="main.orders", name="orders")
    async def orders() -> list[dict[str, int]]:
        if should_fail:
            raise RuntimeError("original extraction error")
        return [{"id": 1}]

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    first = asyncio.run(orders(assquack_config=config))
    first_manifest = first.manifest
    with inspect_database(config, bootstrap=True) as connection:
        old = seed_run(
            connection,
            config.resolved_fragment_directory,
            "f" * 32,
            "success",
            1,
            request_id=first_manifest.request_id,
        )
    original_unlink = Path.unlink

    def deny_old_cleanup(path: Path, missing_ok: bool = False) -> None:
        if path.parent == old:
            raise PermissionError("synthetic cleanup denial")
        original_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", deny_old_cleanup)
    should_fail = fail
    if fail:
        with pytest.raises(RuntimeError, match="original extraction error"):
            asyncio.run(orders(assquack_config=config))
    else:
        with pytest.raises(PermissionError, match="synthetic cleanup denial"):
            asyncio.run(orders(assquack_config=config))
    assert old.exists()
    assert "synthetic cleanup denial" in caplog.text
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT pipeline_status->>'$.materialize.status', "
            "pipeline_status->>'$.materialize.error_message' FROM "
            "assquack_meta.runs ORDER BY runtime DESC LIMIT 1"
        ).fetchone() == (
            ("failed", "original extraction error") if fail else ("success", None)
        )
        if fail:
            assert connection.execute(
                "SELECT _qa_run_id FROM main.orders"
            ).fetchone() == (first_manifest.run_id,)


def test_cache_hit_recovers_interrupted_runs_without_reextracting(
    tmp_path: Path,
) -> None:
    calls = 0

    @asset(table="main.orders", name="orders")
    async def orders() -> list[dict[str, int]]:
        nonlocal calls
        calls += 1
        return [{"id": calls}]

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    first = asyncio.run(orders(assquack_config=config))
    first_manifest = first.manifest
    root = config.resolved_fragment_directory
    with inspect_database(config, bootstrap=True) as connection:
        stale = [
            seed_run(
                connection,
                root,
                str(day) * 32,
                "running",
                day,
                request_id=first_manifest.request_id,
            )
            for day in range(1, 5)
        ]
        unrelated = seed_run(
            connection, root, "f" * 32, "running", 1, request_id="b" * 32
        )

    cached = asyncio.run(orders.cache_first()(assquack_config=config))
    cached_manifest = cached.manifest

    assert cached.cached and cached_manifest.run_id == first_manifest.run_id
    assert calls == 1
    assert not stale[0].exists()
    assert all(path.exists() for path in stale[1:])
    assert unrelated.exists()
    assert fragment_run_directory(
        root, "orders", first_manifest.request_id, first_manifest.run_id
    ).exists()
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT count(*) FROM assquack_meta.runs WHERE materialized_at IS"
            " NULL AND contains(CAST(pipeline_status AS VARCHAR), 'failed') "
            "AND (pipeline_status->>'$.cleanup.error_type') = 'InterruptedRun'"
        ).fetchone() == (4,)
        assert connection.execute(
            "SELECT CASE WHEN materialized_at IS NOT NULL THEN 'success' WHEN"
            " contains(CAST(pipeline_status AS VARCHAR), 'failed') THEN "
            "'failed' ELSE 'running' END FROM assquack_meta.runs WHERE "
            "request_id = ?",
            ["b" * 32],
        ).fetchone() == ("running",)


def test_catalog_cleanup_failure_preserves_successful_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    @asset(table="main.orders", name="orders")
    async def orders() -> list[dict[str, int]]:
        return [{"id": 1}]

    def fail_selection(self, table, successful_runs, failed_runs, current_run_id=None):
        raise duckdb.IOException("synthetic catalog cleanup failure")

    monkeypatch.setattr(AssquackStore, "find_obsolete_fragment_runs", fail_selection)
    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    with pytest.raises(duckdb.IOException, match="synthetic catalog cleanup failure"):
        asyncio.run(orders(assquack_config=config))
    assert "synthetic catalog cleanup failure" in caplog.text
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT CASE WHEN materialized_at IS NOT NULL THEN 'success' WHEN"
            " contains(CAST(pipeline_status AS VARCHAR), 'failed') THEN "
            "'failed' ELSE 'running' END FROM assquack_meta.runs"
        ).fetchone() == ("success",)


def test_equal_timestamps_still_retain_exactly_three_failed_runs(
    tmp_path: Path,
) -> None:
    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    root = config.resolved_fragment_directory
    with inspect_database(config, bootstrap=True) as connection:
        directories = [
            seed_run(connection, root, str(number) * 32, "failed", 1)
            for number in range(1, 6)
        ]
        metadata = AssquackStore(config)
        prune_fragments(metadata, TableReference("main", "orders"), config.retention)
        retained = {path for path in directories if path.exists()}
        assert len(retained) == 3
        prune_fragments(metadata, TableReference("main", "orders"), config.retention)
        assert {path for path in directories if path.exists()} == retained
        assert connection.execute(
            "SELECT count(*) FROM assquack_meta.runs"
        ).fetchone() == (5,)


def test_cancelled_capture_keeps_evidence_and_retry_starts_fresh(
    tmp_path: Path,
) -> None:
    interrupted = True
    entered = asyncio.Event()

    @asset(table="main.cancelled", name="source")
    async def source() -> AsyncIterator[list[dict[str, int]]]:
        yield [{"id": 1 if interrupted else 2}]
        if interrupted:
            entered.set()
            await asyncio.Event().wait()

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1),
        home=tmp_path,
        ingestion=IngestionConfig(fragment_target_mb=0.000001),
    )

    async def cancel_capture() -> None:
        task = asyncio.create_task(source(assquack_config=config))
        await asyncio.wait_for(entered.wait(), timeout=5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_capture())
    with inspect_database(config) as connection:
        row = connection.execute(
            "SELECT run_id, CASE WHEN materialized_at IS NOT NULL THEN "
            "'success' WHEN contains(CAST(pipeline_status AS VARCHAR), "
            "'failed') THEN 'failed' ELSE 'running' END, request_id FROM "
            "assquack_meta.runs"
        ).fetchone()
        assert row is not None and row[1] == "failed"
        failed_id = row[0]
    failed_directory = fragment_run_directory(
        config.resolved_fragment_directory, "source", row[2], failed_id
    )
    assert (failed_directory / "fragment=000000.ndjson").read_text() == '{"id":1}\n'
    assert not (failed_directory / "_COMPLETE").exists()

    interrupted = False
    result = asyncio.run(source(assquack_config=config))
    result_manifest = result.manifest
    assert result_manifest.run_id != failed_id
    assert failed_directory.exists()
    with inspect_database(config) as connection:
        assert connection.execute("SELECT id FROM main.cancelled").fetchall() == [(2,)]


def test_staging_cleanup_failure_does_not_report_committed_run_as_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    @asset(table="main.orders", name="orders")
    async def orders() -> list[dict[str, int]]:
        return [{"id": 1}]

    monkeypatch.setattr(
        AssquackStore,
        "prune_staging",
        Mock(side_effect=duckdb.IOException("staging cleanup failed")),
    )
    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    with pytest.raises(duckdb.IOException, match="staging cleanup failed"):
        asyncio.run(orders(assquack_config=config))
    assert "staging cleanup failed" in caplog.text
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT CASE WHEN materialized_at IS NOT NULL THEN 'success' WHEN"
            " contains(CAST(pipeline_status AS VARCHAR), 'failed') THEN "
            "'failed' ELSE 'running' END FROM assquack_meta.runs"
        ).fetchone() == ("success",)
        assert connection.execute("SELECT id FROM main.orders").fetchall() == [(1,)]


def test_abort_cleanup_failure_does_not_mask_extraction_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    @asset(table="main.orders", name="orders")
    async def orders() -> list[dict[str, int]]:
        raise RuntimeError("original extraction error")

    monkeypatch.setattr(
        importlib.import_module("assquack._collector").NDJSONFragmentWriter,
        "abort",
        Mock(side_effect=OSError("abort cleanup failed")),
    )
    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    with pytest.raises(RuntimeError, match="original extraction error"):
        asyncio.run(orders(assquack_config=config))
    assert "abort cleanup failed" in caplog.text
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT pipeline_status->>'$.materialize.status', "
            "pipeline_status->>'$.materialize.error_message' FROM "
            "assquack_meta.runs"
        ).fetchone() == ("failed", "original extraction error")


@pytest.mark.parametrize("successful,failed", [(1, 3), (2, 1), (0, 0)])
def test_arguments_and_operations_share_table_retention(tmp_path, successful, failed):
    @asset("main.shared", name="first")
    def first(value: int, fail: bool = False):
        if fail:
            raise ValueError("source failed")
        return [{"value": value}]

    @asset("MAIN.SHARED", name="first", operation_name="second")
    def second(value: int, fail: bool = False):
        if fail:
            raise ValueError("source failed")
        return [{"value": value}]

    config = AssquackConfig(
        home=tmp_path,
        retention=RetentionPolicy(
            successful_fragment_runs=successful,
            failed_fragment_runs=failed,
        ),
    )
    successes = [asyncio.run(first(i, assquack_config=config)) for i in range(3)]
    successes.append(asyncio.run(second(3, assquack_config=config)))
    for i in range(5):
        with pytest.raises(ValueError, match="source failed"):
            asyncio.run(second(i, True, assquack_config=config))

    with inspect_database(config) as connection:
        records = connection.execute(
            "SELECT r.run_id, r.request_id, a.asset_name, CASE WHEN "
            "r.materialized_at IS NOT NULL THEN 'success' ELSE 'failed' END "
            "FROM assquack_meta.runs r "
            "JOIN assquack_meta.assets a USING (asset_id) "
            "ORDER BY runtime DESC"
        ).fetchall()
        assert connection.execute("SELECT value FROM main.shared").fetchall() == [(3,)]
        assert len(records) == 9
    kept = {"success": 0, "failed": 0}
    for run_id, request_id, name, status in records:
        directory = fragment_run_directory(
            config.resolved_fragment_directory, name, request_id, run_id
        )
        if directory.exists():
            kept[status] += 1
    assert kept == {"success": successful, "failed": failed}
    cached = asyncio.run(second.cache_first()(3, assquack_config=config))
    cached_manifest = cached.manifest
    assert cached.cached and cached_manifest.run_id == successes[-1].run_id


def test_changed_fragment_root_cleans_original_directory(tmp_path):
    @asset("main.orders", name="orders")
    def orders(value: int):
        return [{"value": value}]

    first_config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1),
        home=tmp_path,
        ingestion=IngestionConfig(fragment_directory=tmp_path / "first-root"),
    )
    second_config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1),
        home=tmp_path,
        ingestion=IngestionConfig(fragment_directory=tmp_path / "second-root"),
    )
    first = asyncio.run(orders(1, assquack_config=first_config))
    first_manifest = first.manifest
    latest = asyncio.run(orders(2, assquack_config=second_config))
    latest_manifest = latest.manifest
    assert not fragment_run_directory(
        first_config.resolved_fragment_directory,
        "orders",
        first_manifest.request_id,
        first_manifest.run_id,
    ).exists()
    assert fragment_run_directory(
        second_config.resolved_fragment_directory,
        "orders",
        latest_manifest.request_id,
        latest_manifest.run_id,
    ).exists()


def test_new_asset_writing_another_table_keeps_original_history(tmp_path):
    @asset("main.first", name="shared")
    def source():
        return [{"id": 1}]

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    first = asyncio.run(source(assquack_config=config))
    first_manifest = first.manifest
    second_asset = source.with_options(table="main.second", name="second")
    second = asyncio.run(second_asset(assquack_config=config))
    second_manifest = second.manifest
    latest = asyncio.run(second_asset(assquack_config=config))
    latest_manifest = latest.manifest
    assert (
        first_manifest.request_id
        != second_manifest.request_id
        == latest_manifest.request_id
    )
    root = config.resolved_fragment_directory
    assert fragment_run_directory(
        root, "shared", first_manifest.request_id, first_manifest.run_id
    ).exists()
    assert not fragment_run_directory(
        root, "second", second_manifest.request_id, second_manifest.run_id
    ).exists()


@pytest.mark.parametrize("other_destination", ["database", "schema"])
def test_same_table_name_in_other_destinations_has_separate_retention(
    tmp_path, other_destination
):
    @asset("main.orders", name="orders")
    def orders():
        return [{"id": 1}]

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path / "first"
    )
    first = asyncio.run(orders(assquack_config=config))
    first_manifest = first.manifest
    other_config = (
        AssquackConfig(
            retention=RetentionPolicy(successful_fragment_runs=1),
            home=tmp_path / "second",
            attachment_name="second",
        )
        if other_destination == "database"
        else config
    )
    other_asset = (
        orders.with_options(table="other.orders", name="other_orders")
        if other_destination == "schema"
        else orders
    )
    asyncio.run(other_asset(assquack_config=other_config))
    asyncio.run(other_asset(assquack_config=other_config))
    assert fragment_run_directory(
        config.resolved_fragment_directory,
        "orders",
        first_manifest.request_id,
        first_manifest.run_id,
    ).exists()


def test_recovery_covers_other_identities_but_preserves_active_export(tmp_path):
    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    root = config.resolved_fragment_directory
    with inspect_database(config, bootstrap=True) as connection:
        active = seed_run(connection, root, "1" * 32, "success", 1)
        connection.execute(
            "UPDATE assquack_meta.runs "
            "SET pipeline_status=json_merge_patch("
            'pipeline_status, \'{"export":{"status":"running"},'
            '"cleanup":{"status":"unstarted"}}\')'
        )
        abandoned = seed_run(
            connection,
            root,
            "2" * 32,
            "running",
            2,
            request_id="b" * 32,
            table="orders",
        )
        published = seed_run(
            connection,
            root,
            "3" * 32,
            "success",
            3,
            request_id="c" * 32,
            table="orders",
        )
        connection.execute(
            "UPDATE assquack_meta.runs "
            "SET pipeline_status=json_merge_patch("
            'pipeline_status, \'{"export":{"status":"failed"}}\') '
            "WHERE run_id=?",
            ["3" * 32],
        )
        repository = AssquackStore(config)
        table = TableReference("main", "orders")
        repository.recover_interrupted_runs(table, ("1" * 32,))
        prune_fragments(
            repository,
            table,
            RetentionPolicy(successful_fragment_runs=1, failed_fragment_runs=0),
        )
        assert active.exists() and published.exists()
        assert not abandoned.exists()
        assert connection.execute(
            "SELECT pipeline_status->>'$.publish.status', "
            "pipeline_status->>'$.export.status' FROM assquack_meta.runs "
            "WHERE run_id=?",
            ["1" * 32],
        ).fetchone() == ("success", "running")


@pytest.mark.parametrize("missing_column", ["pipeline_status"])
def test_older_metadata_schema_requires_fresh_database_without_deleting_data(
    tmp_path, missing_column
):
    from assquack._storage.catalog import bootstrap_database

    config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1), home=tmp_path
    )
    with inspect_database(config, bootstrap=True) as connection:
        connection.execute("CREATE TABLE preserved AS SELECT 42 AS value")
        connection.execute(
            f"ALTER TABLE assquack_meta.runs DROP COLUMN {missing_column}"
        )
        with pytest.raises(ValueError, match="incompatible Assquack metadata schema"):
            bootstrap_database(connection, config.attachment_name)
        assert connection.execute("SELECT value FROM preserved").fetchall() == [(42,)]


def test_run_config_snapshot_keeps_nested_settings_and_resolved_paths(
    tmp_path, monkeypatch
):
    from assquack import FileSystemDestination

    class ProjectConfig(AssquackConfig):
        project_label: str = "example"

    monkeypatch.chdir(tmp_path)
    config = ProjectConfig(
        home=Path("workspace"),
        exports=FileSystemDestination(base_uri="./exports", auth="none"),
        retention=RetentionPolicy(successful_fragment_runs=2),
    )

    @asset("main.orders", name="orders")
    def orders():
        return [{"id": 1}]

    result = asyncio.run(orders(assquack_config=config))
    result_manifest = result.manifest
    with inspect_database(config) as connection:
        row = connection.execute(
            "SELECT config, typeof(config) FROM assquack_meta.runs WHERE run_id=?",
            [result_manifest.run_id],
        ).fetchone()
    assert row is not None and row[1] == "JSON"
    snapshot = json.loads(row[0])
    expected = config.model_dump(mode="json", by_alias=True)
    expected["home"] = str(tmp_path / "workspace")
    expected["database_path"] = str(tmp_path / "workspace" / "assquack.duckdb")
    expected["ingestion"]["fragment_directory"] = str(
        tmp_path / "workspace" / "fragments" / f"database_id={config.database_id}"
    )
    expected["duckdb"]["temp_directory"] = str(tmp_path / "workspace" / "tmp")
    assert snapshot == expected
    assert snapshot["schema"] == {"replace": "current_run"}
    assert snapshot["project_label"] == "example"
    assert snapshot["exports"] == {
        "base_uri": "./exports",
        "auth": "none",
        "path": None,
        "format": None,
    }

    # Later edits and environment values must not rewrite an earlier run's settings.
    config.retention.successful_fragment_runs = 0
    monkeypatch.setenv(
        "ASSQUACK_INGESTION__FRAGMENT_DIRECTORY", str(tmp_path / "elsewhere")
    )
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT config FROM assquack_meta.runs WHERE run_id=?",
            [result_manifest.run_id],
        ).fetchone() == (row[0],)


def test_cleanup_uses_snapshot_path_after_working_directory_changes(
    tmp_path, monkeypatch
):
    original = tmp_path / "original"
    original.mkdir()
    later = tmp_path / "later"
    later.mkdir()
    monkeypatch.chdir(original)
    first_config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1),
        home=tmp_path / "database",
        ingestion=IngestionConfig(
            fragment_directory=Path("relative-fragments"),
        ),
    )

    @asset("main.orders", name="orders")
    def orders(value: int):
        return [{"id": value}]

    first = asyncio.run(orders(1, assquack_config=first_config))
    first_manifest = first.manifest
    first_directory = fragment_run_directory(
        original / "relative-fragments" / f"database_id={first_config.database_id}",
        "orders",
        first_manifest.request_id,
        first_manifest.run_id,
    )
    assert first_directory.exists()
    monkeypatch.chdir(later)
    second_config = AssquackConfig(
        retention=RetentionPolicy(successful_fragment_runs=1),
        home=tmp_path / "database",
        ingestion=IngestionConfig(
            fragment_directory=Path("relative-fragments"),
        ),
    )
    second = asyncio.run(orders(2, assquack_config=second_config))
    second_manifest = second.manifest
    assert not first_directory.exists()
    assert fragment_run_directory(
        later / "relative-fragments" / f"database_id={second_config.database_id}",
        "orders",
        second_manifest.request_id,
        second_manifest.run_id,
    ).exists()


@pytest.mark.parametrize("historical_runs", [0, 250])
def test_fragment_discovery_does_not_probe_pruned_run_or_request_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, historical_runs: int
):
    config = AssquackConfig(home=tmp_path)
    root = config.resolved_fragment_directory
    with inspect_database(config, bootstrap=True) as connection:
        old = seed_run(connection, root, "a" * 32, "success", 1)
        latest = seed_run(connection, root, "b" * 32, "success", 2)
        connection.execute(
            "INSERT INTO assquack_meta.requests "
            "(request_id, asset_id, operation_name, materialization_mode) "
            "SELECT md5('old-request-' || i), asset_id, 'orders', 'replace' "
            "FROM assquack_meta.assets CROSS JOIN range(?) AS history(i)",
            [historical_runs],
        )
        connection.execute(
            "INSERT INTO assquack_meta.runs "
            "(run_id, request_id, asset_id, runtime, materialized_at, config, "
            "pipeline_status) "
            "SELECT md5('old-run-' || i), md5('old-request-' || i), asset_id, "
            "runtime, materialized_at, config, pipeline_status "
            "FROM assquack_meta.runs CROSS JOIN range(?) AS history(i) "
            "WHERE run_id = ?",
            [historical_runs, "a" * 32],
        )
        store = AssquackStore(config)
        original_iterdir = Path.iterdir
        original_exists = Path.exists
        scans = []
        probes = []

        def iterdir(path):
            scans.append(path)
            return original_iterdir(path)

        def exists(path, **kwargs):
            probes.append(path)
            return original_exists(path, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "iterdir", iterdir)
            patch.setattr(Path, "exists", exists)
            obsolete = store.find_obsolete_fragment_runs(
                TableReference("main", "orders"), successful_runs=1, failed_runs=3
            )

        assert [run.run_id for run in obsolete] == ["a" * 32]
        assert probes == []
        assert scans == [old.parent.parent, old.parent]
        assert latest.exists()


def test_cache_only_roots_are_not_scanned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    calls = 0

    @asset("main.orders", name="orders")
    def orders():
        nonlocal calls
        calls += 1
        return [{"id": 1}]

    original = AssquackConfig(home=tmp_path)
    asyncio.run(orders(assquack_config=original))
    cached_config = AssquackConfig(
        home=tmp_path,
        ingestion=IngestionConfig(fragment_directory=tmp_path / "cache-only-root"),
    )
    cached = asyncio.run(orders.cache_first()(assquack_config=cached_config))
    assert cached.cached and calls == 1
    store = AssquackStore(cached_config)
    original_lstat = Path.lstat
    visited = []

    def lstat(path):
        visited.append(path)
        return original_lstat(path)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "lstat", lstat)
        assert (
            store.find_obsolete_fragment_runs(
                TableReference("main", "orders"), successful_runs=0, failed_runs=3
            )
            == []
        )
    assert visited
    assert not any(
        path.is_relative_to(cached_config.resolved_fragment_directory)
        for path in visited
    )


def test_discovery_does_not_visit_unknown_or_active_only_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = AssquackConfig(home=tmp_path)
    root = config.resolved_fragment_directory
    with inspect_database(config, bootstrap=True) as connection:
        old = seed_run(connection, root, "a" * 32, "success", 1)
        latest = seed_run(connection, root, "b" * 32, "success", 2)
        active = seed_run(
            connection,
            root,
            "c" * 32,
            "running",
            3,
            request_id="b" * 32,
            table="orders",
        )
        unknown = fragment_run_directory(root, "orders", "c" * 32, "d" * 32)
        unknown.mkdir(parents=True)
        original_iterdir = Path.iterdir

        def iterdir(path):
            assert path not in {active.parent, unknown.parent}
            return original_iterdir(path)

        monkeypatch.setattr(Path, "iterdir", iterdir)
        prune_fragments(
            AssquackStore(config),
            TableReference("main", "orders"),
            RetentionPolicy(successful_fragment_runs=1, failed_fragment_runs=0),
        )
        assert not old.exists()
        assert latest.exists() and active.exists() and unknown.exists()


@pytest.mark.parametrize("denied_location", ["asset", "request"])
def test_fragment_listing_failure_is_recorded_as_cleanup_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, denied_location: str
):
    config = AssquackConfig(
        home=tmp_path, retention=RetentionPolicy(successful_fragment_runs=1)
    )

    @asset("main.orders", name="orders")
    def orders():
        return [{"id": 1}]

    first = asyncio.run(orders(assquack_config=config))
    directory = first.incoming_artifact.directory
    assert directory is not None
    denied = directory.parent.parent if denied_location == "asset" else directory.parent
    failure = PermissionError("fragment directory listing denied")
    original_iterdir = Path.iterdir

    def iterdir(path):
        if path == denied:
            raise failure
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    with pytest.raises(PermissionError) as raised:
        asyncio.run(orders(assquack_config=config))
    assert raised.value is failure
    with inspect_database(config) as connection:
        row = connection.execute(
            "SELECT pipeline_status, materialized_at FROM assquack_meta.runs "
            "WHERE run_id != ?",
            [first.run_id],
        ).fetchone()
        assert row is not None and row[1] is not None
        stages = json.loads(row[0])
        assert stages["publish"] == {"status": "success"}
        assert stages["cleanup"] == {
            "status": "failed",
            "error_type": "PermissionError",
            "error_message": str(failure),
        }
