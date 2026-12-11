import asyncio
import importlib
from datetime import timedelta
from pathlib import Path

import pytest

from assquack import (
    ArtifactExpiredError,
    AssetNameConflictError,
    AssquackConfig,
    AssquackResult,
    RetentionPolicy,
    asset,
)
from database_helpers import inspect_database


def test_default_retention_keeps_staging_and_expires_original_input(tmp_path):
    @asset("main.orders", config=AssquackConfig(home=tmp_path))
    def orders(value):
        return [{"value": value}]

    first = asyncio.run(orders(1))
    incoming = first.incoming_artifact
    assert incoming is not None
    assert not any(Path(fragment.path).exists() for fragment in incoming.fragments)
    relation = asyncio.run(incoming.query("SELECT value"))
    assert relation is not None
    assert relation.fetchall() == [(1,)]
    second = asyncio.run(orders(2))
    assert first.run_id != second.run_id
    assert first.asset.exists()
    assert first.asset.manifest == second.manifest
    assert incoming.row_count == 1 and incoming.run_id == first.run_id
    with pytest.raises(ArtifactExpiredError, match=first.run_id):
        asyncio.run(incoming.query())


@pytest.mark.parametrize("empty", [False, True])
def test_pruned_staging_expires_even_when_raw_fragments_are_retained(tmp_path, empty):
    config = AssquackConfig(
        home=tmp_path,
        retention=RetentionPolicy(
            successful_staging_runs=0, successful_fragment_runs=1
        ),
    )

    @asset("main.orders", config=config)
    def orders():
        return [] if empty else [{"value": 1}]

    result = asyncio.run(orders())
    incoming = result.incoming_artifact
    assert incoming is not None
    assert incoming.directory is not None and incoming.directory.exists()
    assert all(Path(fragment.path).exists() for fragment in incoming.fragments)
    assert incoming.row_count == (0 if empty else 1)
    with pytest.raises(ArtifactExpiredError, match=result.run_id):
        asyncio.run(incoming.query())


def test_retained_staging_query_never_rereads_raw_fragments(tmp_path):
    config = AssquackConfig(
        home=tmp_path,
        retention=RetentionPolicy(successful_fragment_runs=1),
    )

    @asset("main.orders", config=config)
    def orders():
        return [{"value": 1}]

    incoming = asyncio.run(orders()).incoming_artifact
    assert incoming is not None
    Path(incoming.fragments[0].path).write_text("invalid JSON")
    relation = asyncio.run(incoming.query("SELECT value"))
    assert relation is not None
    assert relation.fetchall() == [(1,)]


def test_missing_staging_reports_artifact_unavailable(tmp_path):
    @asset("main.orders", config=AssquackConfig(home=tmp_path))
    def orders():
        return [{"value": 1}]

    result = asyncio.run(orders())
    incoming = result.incoming_artifact
    assert incoming is not None and incoming.staging_table is not None
    with result.asset.store.connection() as connection:
        connection.execute(f"DROP TABLE {incoming.staging_table.sql}")
    with pytest.raises(ArtifactExpiredError):
        asyncio.run(incoming.query())


def test_collected_but_unstaged_artifact_requires_staging(tmp_path):
    from assquack import AssquackArtifact, AssquackStore

    incoming = AssquackArtifact(
        complete=True, store=AssquackStore(AssquackConfig(home=tmp_path))
    )
    with pytest.raises(ValueError, match="Stage the artifact"):
        asyncio.run(incoming.query())


def test_definition_query_refreshes_missing_and_expired_publications(tmp_path):
    calls = []
    config = AssquackConfig(home=tmp_path)

    @asset("main.orders", config=config)
    def orders(value=1):
        calls.append(value)
        return [{"value": value}]

    assert asyncio.run(orders.query("SELECT value")).fetchall() == [(1,)]
    assert asyncio.run(orders.query("SELECT value")).fetchall() == [(1,)]
    assert calls == [1]
    asyncio.run(orders.with_arguments(value=2).query())
    asyncio.run(orders.query())  # Another request replaced the table.
    assert calls == [1, 2, 1]
    with inspect_database(config) as connection:
        connection.execute("DROP TABLE orders")
    asyncio.run(orders.query())
    asyncio.run(orders.cache_first(timedelta(0)).query())
    assert calls == [1, 2, 1, 1, 1]


def test_nested_results_are_data_inputs_and_dotted_template_arguments(tmp_path):
    config = AssquackConfig(home=tmp_path)

    @asset("main.orders", name="orders", config=config)
    def orders():
        return [{"value": 7}]

    @asset("main.copy", config=config)
    async def copied():
        return await orders()

    result = asyncio.run(copied())
    assert isinstance(result, AssquackResult)
    assert asyncio.run(result.asset.query("SELECT value")).fetchall() == [(7,)]

    @asset("main.{source.asset.name}_copy", config=config)
    def named_copy(source):
        return source

    named = asyncio.run(named_copy(asyncio.run(orders())))
    assert named.asset.table.table_name == "orders_copy"
    assert asyncio.run(named.asset.query("SELECT value")).fetchall() == [(7,)]


def test_asset_name_is_stable_and_operations_are_recorded_on_requests_and_runs(
    tmp_path,
):
    config = AssquackConfig(home=tmp_path)
    calls = []

    @asset("main.orders", name="orders", config=config)
    def orders():
        calls.append(1)
        return [{"value": 1}]

    first = asyncio.run(orders())
    second = asyncio.run(orders.with_options(operation_name="deltas")())
    assert first.asset.name == second.asset.name == "orders"
    assert first.manifest.operation_name == "orders"
    assert second.manifest.operation_name == "deltas"
    with pytest.raises(AssetNameConflictError, match="operation_name"):
        asyncio.run(orders.with_options(name="daily_orders")())
    assert calls == [1, 1]
    with inspect_database(config) as connection:
        for table in ("requests", "runs"):
            assert set(
                connection.execute(
                    "SELECT a.asset_name, q.operation_name FROM "
                    "assquack_meta.requests q JOIN assquack_meta.assets a "
                    "USING (asset_id)"
                    if table == "requests"
                    else "SELECT a.asset_name, q.operation_name "
                    "FROM assquack_meta.runs r JOIN assquack_meta.requests q "
                    "USING (request_id) JOIN assquack_meta.assets a "
                    "ON a.asset_id = r.asset_id"
                ).fetchall()
            ) == {("orders", "orders"), ("orders", "deltas")}


def test_request_identity_distinguishes_destinations_and_preserves_defaults(tmp_path):
    config = AssquackConfig(home=tmp_path)

    @asset("main.orders", name="orders", operation_name="deltas", config=config)
    def orders(value=1):
        return [{"value": value}]

    original = orders.request((), {})
    assert orders.request((), {"value": 1}).request_id == original.request_id
    variants = [
        orders.with_options(table="other.orders"),
        orders.with_options(table="main.other"),
        orders.with_options(name="other"),
        orders.with_options(operation_name="full"),
        orders.with_arguments(value=2),
    ]
    assert all(
        item.request((), {}).request_id != original.request_id for item in variants
    )
    equivalent = AssquackConfig(
        home=tmp_path / "elsewhere",
        database_path=tmp_path / "." / "assquack.duckdb",
        attachment_name="different_alias",
        retention=RetentionPolicy(successful_staging_runs=8),
    )
    assert orders.request((), {}, config=equivalent).request_id == original.request_id
    default_operation = orders.with_options(operation_name=None)
    assert (
        default_operation.request((), {}).request_id
        == orders.with_options(operation_name="orders").request((), {}).request_id
    )


def test_failed_publication_retains_staging_and_keeps_prior_asset(
    tmp_path, monkeypatch
):
    config = AssquackConfig(
        home=tmp_path, retention=RetentionPolicy(failed_staging_runs=1)
    )

    @asset("main.orders", config=config)
    def orders(value):
        return [{"value": value}]

    first = asyncio.run(orders(1))
    publication = importlib.import_module("assquack._pipeline.publish")

    def fail(run):
        raise RuntimeError("publication failed")

    monkeypatch.setattr(
        publication.ReplacePublicationStrategy, "publish", lambda *a, **kw: fail(None)
    )
    for value in (2, 3):
        with pytest.raises(RuntimeError, match="publication failed"):
            asyncio.run(orders(value))
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema='assquack_stage'"
        ).fetchone() == (2,)
    assert first.asset.exists()
    assert first.asset.manifest == first.manifest
    assert asyncio.run(first.asset.query("SELECT value")).fetchall() == [(1,)]


def test_overlapping_first_writers_cannot_rename_the_published_asset(tmp_path):
    config = AssquackConfig(home=tmp_path)

    async def run():
        started = asyncio.Event()
        release = asyncio.Event()

        @asset("main.orders", name="slow", config=config)
        async def slow():
            started.set()
            await release.wait()
            return [{"value": 1}]

        @asset("main.orders", name="fast", config=config)
        def fast():
            return [{"value": 2}]

        pending = asyncio.create_task(slow())
        await started.wait()
        with pytest.raises(AssetNameConflictError):
            await fast()
        release.set()
        current = await pending
        assert current.asset.name == "slow"
        assert (await current.asset.query("SELECT value")).fetchall() == [(1,)]

    asyncio.run(run())


def test_operation_templates_follow_independent_bound_definitions(tmp_path):
    @asset(
        "main.{table}",
        name="{table}",
        operation_name="load_{batch}",
        config=AssquackConfig(home=tmp_path),
    )
    def source(table, batch):
        return [{"batch": batch}]

    first = source.with_arguments(table="orders", batch="daily")
    second = first.with_arguments(batch="weekly")
    assert source.operation_name == "load_{batch}"
    assert first.operation_name == "load_daily"
    assert second.operation_name == "load_weekly"
    assert second.request((), {}).operation_name == "load_weekly"
    assert (
        second.with_options(operation_name=None).request((), {}).operation_name
        == "orders"
    )


def test_cached_artifact_query_does_not_open_a_store(monkeypatch):
    from assquack import AssquackArtifact, AssquackStore

    def unexpected_store(*args, **kwargs):
        raise AssertionError("Cached artifact queries must not open a store")

    monkeypatch.setattr(AssquackStore, "__init__", unexpected_store)
    incoming = AssquackArtifact(cached=True)
    assert asyncio.run(incoming.query()) is None
    assert incoming.run_id is None and incoming.store is None


def test_cached_artifact_contributes_no_rows_but_cached_result_uses_asset(tmp_path):
    config = AssquackConfig(home=tmp_path)

    @asset("main.orders", config=config)
    def orders():
        return [{"value": 7}]

    original = asyncio.run(orders())
    cached = asyncio.run(orders.cache_first()())
    assert cached.run_id == original.run_id

    @asset("main.empty_input", config=config)
    def empty_input():
        return cached.incoming_artifact

    empty = asyncio.run(empty_input())
    assert empty.manifest.published_row_count == 0
    assert not empty.incoming_artifact.cached
    relation = asyncio.run(empty.incoming_artifact.query("SELECT count(*)"))
    assert relation is not None and relation.fetchall() == [(0,)]

    @asset("main.copy", config=config)
    def copied():
        return cached

    result = asyncio.run(copied())
    assert asyncio.run(result.asset.query("SELECT value")).fetchall() == [(7,)]
    assert cached.incoming_artifact.run_id is None
