from __future__ import annotations

import asyncio
import json
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import assquack._pipeline as pipeline
from assquack import AssquackConfig, asset
from assquack._run import ACTIVE_RUNS
from assquack._storage.database import CONNECTION_LOCK
from assquack._store import AssquackStore
from database_helpers import inspect_database


@pytest.mark.parametrize(
    "failed_stage", ["resolve", "materialize", "stage", "publish", "export", "cleanup"]
)
def test_pipeline_records_failure_when_a_stage_helper_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_stage: str
):
    config = AssquackConfig(home=tmp_path, exports=str(tmp_path / "exports"))
    failure = ValueError(f"{failed_stage} helper failed")
    original_resolve = pipeline.resolve

    @asset("main.lifecycle", export="lifecycle.parquet")
    def source():
        return [{"id": 1}]

    def fail(run, *args):
        if failed_stage == "resolve":
            original_resolve(run, *args)
        with inspect_database(config) as connection:
            row = connection.execute(
                "SELECT pipeline_status FROM assquack_meta.runs"
            ).fetchone()
            assert row is not None
            stages = json.loads(row[0])
            assert stages[failed_stage] == {"status": "running"}
        raise failure

    async def fail_materialize(run):
        fail(run)

    monkeypatch.setattr(
        pipeline,
        failed_stage,
        fail_materialize if failed_stage == "materialize" else fail,
    )
    with pytest.raises(ValueError) as raised:
        asyncio.run(source(assquack_config=config))
    assert raised.value is failure
    assert any(f"Assquack {failed_stage} failed" in note for note in failure.__notes__)
    assert "fail" in [
        frame.name for frame in traceback.extract_tb(failure.__traceback__)
    ]
    with inspect_database(config) as connection:
        row = connection.execute(
            "SELECT pipeline_status FROM assquack_meta.runs"
        ).fetchone()
        assert row is not None
        stages = json.loads(row[0])
        assert stages[failed_stage] == {
            "status": "failed",
            "error_type": "ValueError",
            "error_message": str(failure),
        }
        if failed_stage != "cleanup":
            assert stages["cleanup"] == {"status": "success"}
        assert connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'assquack_stage'"
        ).fetchone() == (int(failed_stage in {"publish", "export", "cleanup"}),)
    assert not ACTIVE_RUNS


def test_publish_success_save_failure_rolls_back_the_table_and_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = AssquackConfig(home=tmp_path, exports=None)
    value = 1

    @asset("main.lifecycle")
    def source():
        return [{"id": value}]

    first = asyncio.run(source(assquack_config=config))
    first_manifest = first.manifest
    failure = RuntimeError("publish success save failed")
    original_save = AssquackStore.mark_run_successful

    def save(repository, run_id, **kwargs):
        original_save(repository, run_id, **kwargs)
        raise failure

    value = 2
    monkeypatch.setattr(AssquackStore, "mark_run_successful", save)
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(source(assquack_config=config))
    assert raised.value is failure
    with inspect_database(config) as connection:
        assert connection.execute("SELECT id FROM main.lifecycle").fetchall() == [(1,)]
        assert connection.execute(
            "SELECT latest_published_run_id FROM assquack_meta.assets"
        ).fetchone() == (first_manifest.run_id,)
        assert connection.execute(
            "SELECT pipeline_status->'publish'->>'status', materialized_at "
            "FROM assquack_meta.runs WHERE run_id != ?",
            [first_manifest.run_id],
        ).fetchone() == ("failed", None)
    assert not ACTIVE_RUNS


def test_pipeline_records_and_reraises_cancellation_from_materialize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = AssquackConfig(home=tmp_path, exports=None)
    cancellation = asyncio.CancelledError("caller cancelled")

    @asset("main.lifecycle")
    def source():
        pytest.fail("The substituted materialize helper must raise first")

    async def cancel(run):
        raise cancellation

    monkeypatch.setattr(pipeline, "materialize", cancel)
    with pytest.raises(asyncio.CancelledError) as raised:
        asyncio.run(source(assquack_config=config))
    assert raised.value is cancellation
    assert any("Assquack materialize failed" in note for note in cancellation.__notes__)
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT pipeline_status->'materialize'->>'status', "
            "pipeline_status->'materialize'->>'error_type' FROM assquack_meta.runs"
        ).fetchone() == ("failed", "CancelledError")
    assert not ACTIVE_RUNS


@pytest.mark.parametrize("exports_enabled", [True, False])
def test_resolve_keeps_prepared_exports_on_the_run_until_pipeline_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exports_enabled: bool
):
    config = AssquackConfig(
        home=tmp_path, exports=str(tmp_path / "exports") if exports_enabled else None
    )
    original_resolve = pipeline.resolve
    runs = []
    calls = 0

    def inspect_resolved_run(run, resources):
        assert run.export_targets == ()
        assert original_resolve(run, resources) is None
        assert len(run.export_targets) == (1 if exports_enabled else 0)
        for destination, target in run.export_targets:
            assert destination._resolved is not None
            assert target.resolved_uri == str(tmp_path / "exports/lifecycle.parquet")
        runs.append(run)

    @asset("main.lifecycle", export="lifecycle.parquet" if exports_enabled else None)
    def source():
        nonlocal calls
        calls += 1
        return [{"id": 1}]

    monkeypatch.setattr(pipeline, "resolve", inspect_resolved_run)
    first = asyncio.run(source.cache_first()(assquack_config=config))
    first_manifest = first.manifest
    cached = asyncio.run(source.cache_first()(assquack_config=config))
    cached_manifest = cached.manifest

    assert calls == 1
    assert not first.cached and cached.cached
    assert cached_manifest.run_id == first_manifest.run_id
    assert (tmp_path / "exports/lifecycle.parquet").exists() == exports_enabled
    for run in runs:
        assert run.outcome == "success"
        assert run.pipeline_status["export"] == {
            "status": "success" if exports_enabled else "skipped"
        }
        for destination, _ in run.export_targets:
            assert destination._resolved is None


def test_cached_call_records_its_own_diagnostics_without_republishing(tmp_path: Path):
    config = AssquackConfig(home=tmp_path, exports=None)
    calls = 0

    @asset("main.lifecycle")
    def source():
        nonlocal calls
        calls += 1
        return [{"id": 1}]

    first = asyncio.run(source(assquack_config=config))
    cached = asyncio.run(source.cache_first()(assquack_config=config))
    assert calls == 1
    assert cached.cached
    assert cached.manifest.run_id == first.manifest.run_id
    assert asyncio.run(cached.incoming_artifact.query()) is None
    with inspect_database(config) as connection:
        rows = connection.execute(
            "SELECT run_id, materialized_at, pipeline_status FROM assquack_meta.runs "
            "ORDER BY runtime"
        ).fetchall()
        assert len(rows) == 2
        assert rows[0][0] == first.manifest.run_id
        assert rows[0][1] is not None
        assert rows[1][0] != rows[0][0]
        assert rows[1][1] is None
        stages = json.loads(rows[1][2])
        assert stages == {
            name: {"status": "success" if name in {"resolve", "cleanup"} else "skipped"}
            for name in (
                "resolve",
                "materialize",
                "stage",
                "publish",
                "export",
                "cleanup",
            )
        }
        assert connection.execute(
            "SELECT latest_published_run_id FROM assquack_meta.assets"
        ).fetchone() == (first.manifest.run_id,)


def test_export_and_cleanup_failures_preserve_both_diagnostics_and_original_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = AssquackConfig(home=tmp_path, exports=str(tmp_path / "exports"))
    export_error = ValueError("export destination unavailable")
    cleanup_error = PermissionError("staging table cleanup denied")

    @asset("main.lifecycle", export="lifecycle.parquet")
    def source():
        return [{"id": 1}]

    def fail_export(run):
        raise export_error

    def fail_cleanup(*args):
        raise cleanup_error

    monkeypatch.setattr(pipeline, "export", fail_export)
    monkeypatch.setattr(AssquackStore, "prune_staging", fail_cleanup)
    with pytest.raises(ValueError) as raised:
        asyncio.run(source(assquack_config=config))
    assert raised.value is export_error
    assert any("Cleanup also failed" in note for note in export_error.__notes__)
    with inspect_database(config) as connection:
        row = connection.execute(
            "SELECT run_id, materialized_at, pipeline_status FROM assquack_meta.runs"
        ).fetchone()
        assert row is not None
        run_id, materialized_at, status = row
        stages = json.loads(status)
        assert stages["publish"] == {"status": "success"}
        assert stages["export"] == {
            "status": "failed",
            "error_type": "ValueError",
            "error_message": str(export_error),
        }
        assert stages["cleanup"] == {
            "status": "failed",
            "error_type": "PermissionError",
            "error_message": str(cleanup_error),
        }
        assert materialized_at is not None
        assert connection.execute("SELECT id FROM main.lifecycle").fetchall() == [(1,)]
        assert connection.execute(
            "SELECT latest_published_run_id FROM assquack_meta.assets"
        ).fetchone() == (run_id,)
    assert not ACTIVE_RUNS


@pytest.mark.parametrize(
    ("cached", "earlier_failure", "release_failure"),
    [
        (False, False, False),
        (True, False, False),
        (True, True, False),
        (True, False, True),
    ],
)
def test_cleanup_entry_failure_releases_resources_and_preserves_original_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cached: bool,
    earlier_failure: bool,
    release_failure: bool,
):
    config = AssquackConfig(home=tmp_path, exports=str(tmp_path / "exports"))
    cleanup_error = RuntimeError("cleanup start could not be saved")
    export_error = ValueError("export failed first")
    release_error = OSError("resource release failed too")

    @asset("main.lifecycle", export="lifecycle.parquet")
    def source():
        return [{"id": 1}]

    if cached:
        asyncio.run(source(assquack_config=config))

    original_resolve = pipeline.resolve
    original_save = AssquackStore.save_run_state
    resolved = []

    def fail_release():
        raise release_error

    def capture_resources(run, resources):
        original_resolve(run, resources)
        resolved.append((run, resources))
        if release_failure:
            resources.callback(fail_release)

    def save(store, run):
        if run.pipeline_status["cleanup"]["status"] == "running":
            raise cleanup_error
        original_save(store, run)

    def fail_export(run):
        raise export_error

    def acquire_from_another_thread():
        acquired = CONNECTION_LOCK.acquire(timeout=1)
        if acquired:
            CONNECTION_LOCK.release()
        return acquired

    monkeypatch.setattr(pipeline, "resolve", capture_resources)
    monkeypatch.setattr(AssquackStore, "save_run_state", save)
    if earlier_failure:
        monkeypatch.setattr(pipeline, "export", fail_export)

    try:
        expected = export_error if earlier_failure else cleanup_error
        with pytest.raises(type(expected)) as raised:
            asyncio.run(source.cache_first()(assquack_config=config))
        assert raised.value is expected
        run, _ = resolved[0]
        assert (run.cached is not None) is cached
        assert all(
            destination._resolved is None for destination, _ in run.export_targets
        )
        with ThreadPoolExecutor(max_workers=1) as executor:
            assert executor.submit(acquire_from_another_thread).result()
        assert run.pipeline_status["cleanup"] == {
            "status": "failed",
            "error_type": "RuntimeError",
            "error_message": str(cleanup_error),
        }
        if earlier_failure:
            assert any("Cleanup also failed" in note for note in export_error.__notes__)
        if release_failure:
            assert any(str(release_error) in note for note in cleanup_error.__notes__)
        assert not ACTIVE_RUNS
    finally:
        # Keep a failing regression from leaking its lock into later tests.
        for _, resources in resolved:
            resources.close()


@pytest.mark.parametrize("failed_stage", ["materialize", "stage", "publish"])
def test_cached_skip_write_failure_records_error_and_releases_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_stage: str
):
    config = AssquackConfig(home=tmp_path, exports=str(tmp_path / "exports"))
    calls = 0

    @asset("main.lifecycle", export="lifecycle.parquet")
    def source():
        nonlocal calls
        calls += 1
        return [{"id": 1}]

    first = asyncio.run(source(assquack_config=config))
    failure = OSError(f"could not save skipped {failed_stage}")
    original_save = AssquackStore.save_run_state
    original_resolve = pipeline.resolve
    resolved = []
    failure_pending = True

    def capture_run(run, resources):
        original_resolve(run, resources)
        resolved.append(run)

    def save(store, run):
        nonlocal failure_pending
        if failure_pending and run.pipeline_status[failed_stage]["status"] == "skipped":
            failure_pending = False
            raise failure
        original_save(store, run)

    def acquire_from_another_thread():
        acquired = CONNECTION_LOCK.acquire(timeout=1)
        if acquired:
            CONNECTION_LOCK.release()
        return acquired

    monkeypatch.setattr(pipeline, "resolve", capture_run)
    monkeypatch.setattr(AssquackStore, "save_run_state", save)
    with pytest.raises(OSError) as raised:
        asyncio.run(source.cache_first()(assquack_config=config))
    assert raised.value is failure
    assert not failure_pending
    assert calls == 1
    run = resolved[0]
    assert run.cached is not None
    assert run.outcome == "failed"
    assert all(destination._resolved is None for destination, _ in run.export_targets)
    with ThreadPoolExecutor(max_workers=1) as executor:
        assert executor.submit(acquire_from_another_thread).result()
    assert not ACTIVE_RUNS

    with inspect_database(config) as connection:
        row = connection.execute(
            "SELECT pipeline_status FROM assquack_meta.runs WHERE run_id = ?",
            [run.id],
        ).fetchone()
        assert row is not None
        stages = json.loads(row[0])
        expected = {
            name: {"status": "success" if name in {"resolve", "cleanup"} else "skipped"}
            for name in (
                "resolve",
                "materialize",
                "stage",
                "publish",
                "export",
                "cleanup",
            )
        }
        expected[failed_stage] = {
            "status": "failed",
            "error_type": "OSError",
            "error_message": str(failure),
        }
        assert stages == expected
        assert connection.execute("SELECT id FROM main.lifecycle").fetchall() == [(1,)]
        assert connection.execute(
            "SELECT latest_published_run_id FROM assquack_meta.assets"
        ).fetchone() == (first.run_id,)
