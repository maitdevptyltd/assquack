from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest

from assquack import AssquackConfig, RetentionPolicy, asset
from assquack._errors import AssetNameConflictError, ExportError
from database_helpers import inspect_database


def test_config_changes_warn_and_apply_on_cache_hits_without_rewriting_history(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    calls = 0

    @asset("main.orders", name="orders")
    def orders():
        nonlocal calls
        calls += 1
        return [{"id": 1}]

    original = AssquackConfig(home=tmp_path, exports=None)
    first = asyncio.run(orders(assquack_config=original))
    changed = original.model_copy(
        update={"retention": RetentionPolicy(successful_staging_runs=0)}
    )
    with caplog.at_level("WARNING", logger="assquack._store"):
        cached = asyncio.run(orders.cache_first()(assquack_config=changed))
    assert calls == 1 and cached.cached
    assert cached.manifest.run_id == first.manifest.run_id
    assert "retention.successful_staging_runs" in caplog.text
    with inspect_database(changed) as connection:
        row = connection.execute(
            "SELECT config, latest_published_run_id FROM assquack_meta.assets"
        ).fetchone()
        assert row is not None
        recorded, publication = row
        assert json.loads(recorded)["retention"]["successful_staging_runs"] == 0
        assert publication == first.manifest.run_id
        history = connection.execute(
            "SELECT config FROM assquack_meta.runs ORDER BY runtime"
        ).fetchall()
        assert [
            json.loads(row[0])["retention"]["successful_staging_runs"]
            for row in history
        ] == [1, 0]
        assert connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='assquack_stage'"
        ).fetchone() == (0,)


def test_database_path_does_not_change_identity_but_empty_database_has_no_cache(
    tmp_path: Path,
):
    calls = 0

    @asset("main.orders", name="orders")
    def orders(value: int = 1):
        nonlocal calls
        calls += 1
        return [{"id": value}]

    first_config = AssquackConfig(
        home=tmp_path / "first", attachment_name="first", exports=None
    )
    second_config = AssquackConfig(
        home=tmp_path / "second", attachment_name="second", exports=None
    )
    first_request = orders.request((), {}, config=first_config)
    second_request = orders.request((1,), {}, config=second_config)
    assert first_request.asset_id == second_request.asset_id
    assert first_request.request_id == second_request.request_id
    for identifier in (first_request.asset_id, first_request.request_id):
        assert re.fullmatch("[0-9a-f]{32}", identifier)
    first = asyncio.run(orders.cache_first()(assquack_config=first_config))
    second = asyncio.run(orders.cache_first()(assquack_config=second_config))
    assert calls == 2
    assert not first.cached and not second.cached
    assert first.manifest.run_id != second.manifest.run_id
    assert re.fullmatch("[0-9a-f]{32}", second.manifest.run_id)


def test_asset_name_and_table_are_independently_unique(tmp_path: Path):
    @asset("main.orders", name="orders")
    def orders():
        return [{"id": 1}]

    config = AssquackConfig(home=tmp_path, exports=None)
    asyncio.run(orders(assquack_config=config))
    for definition in (
        orders.with_options(name="another_name"),
        orders.with_options(table="main.another_table"),
    ):
        with pytest.raises(AssetNameConflictError):
            asyncio.run(definition(assquack_config=config))
    other_operation = orders.with_options(operation_name="nightly_refresh")
    second = asyncio.run(other_operation(assquack_config=config))
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT count(*) FROM assquack_meta.assets"
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT count(*) FROM assquack_meta.requests"
        ).fetchone() == (2,)
        assert connection.execute(
            "SELECT count(DISTINCT asset_id) FROM assquack_meta.requests"
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT latest_published_run_id FROM assquack_meta.assets"
        ).fetchone() == (second.manifest.run_id,)


def test_export_without_destination_fails_before_source_and_records_resolve_error(
    tmp_path: Path,
):
    @asset("main.orders", export="orders.parquet")
    def orders():
        pytest.fail("Missing export configuration must be detected before source work")

    config = AssquackConfig(home=tmp_path, exports=None)
    with pytest.raises(ExportError, match=r"config\.exports"):
        asyncio.run(orders(assquack_config=config))
    with inspect_database(config) as connection:
        row = connection.execute(
            "SELECT pipeline_status, materialized_at FROM assquack_meta.runs"
        ).fetchone()
        assert row is not None
        status, materialized = row
        stages = json.loads(status)
        assert stages["resolve"]["status"] == "failed"
        assert stages["resolve"]["error_type"] == "ExportError"
        assert stages["materialize"] == {"status": "skipped"}
        assert stages["cleanup"] == {"status": "success"}
        assert materialized is None
    assert not config.resolved_fragment_directory.exists()


def test_directoryless_failure_does_not_consume_fragment_retention_allowance(
    tmp_path: Path,
):
    @asset("main.orders", export="orders.parquet")
    def orders():
        yield [{"id": 1}]
        raise ValueError("source stopped after downloading data")

    config = AssquackConfig(home=tmp_path, exports=str(tmp_path / "exports"))
    for _ in range(3):
        with pytest.raises(ValueError, match=r"source stopped"):
            asyncio.run(orders(assquack_config=config))
    before = set(
        config.resolved_fragment_directory.glob("asset=*/request_id=*/run_id=*")
    )
    assert len(before) == 3
    with pytest.raises(ExportError):
        asyncio.run(orders(assquack_config=config.model_copy(update={"exports": None})))
    after = set(
        config.resolved_fragment_directory.glob("asset=*/request_id=*/run_id=*")
    )
    assert after == before
    assert all(list(directory.glob("fragment=*")) for directory in after)
