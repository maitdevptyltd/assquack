from __future__ import annotations

import asyncio
import importlib
from collections.abc import Callable
from pathlib import Path

import duckdb
import pytest

from assquack import AssquackConfig, IngestionConfig, SchemaConfig, asset
from assquack._storage.fragment_writer import FragmentFile
from assquack._storage.json_reader import JsonReadRecovery
from assquack._storage.schemas import (
    ProjectionSpec,
    SchemaStrategy,
    replace_schema_strategy,
)
from assquack._store import AssquackStore
from database_helpers import inspect_database

stage_module = importlib.import_module("assquack._pipeline.stage")


def test_replacement_uses_only_current_fragments(
    tmp_path: Path,
) -> None:
    rows: list[dict[str, object]] = [
        {
            "id": 1,
            "amount": 2.5,
            "removed": "old",
            "shape": "old",
            "items": ["old"],
        }
    ]

    @asset(table="main.current_schema")
    async def source() -> list[dict[str, object]]:
        return rows

    config = AssquackConfig(
        home=tmp_path,
        ingestion=IngestionConfig(fragment_target_mb=0.000001),
    )
    asyncio.run(source(assquack_config=config))
    rows[:] = [
        {"id": 2, "amount": 3, "shape": {"name": "two"}, "items": [1]},
        {"id": 3, "amount": 4, "shape": {"extra": True}, "items": [2, 3]},
        {"id": 4, "amount": None, "late": "present"},
    ]
    asyncio.run(source(assquack_config=config))

    with inspect_database(config) as connection:
        schema = dict(
            (row[0], row[1])
            for row in connection.execute("DESCRIBE main.current_schema").fetchall()
        )
        actual = connection.execute(
            """
            SELECT id, amount, shape.name, shape.extra, items, late
            FROM main.current_schema ORDER BY id
            """
        ).fetchall()
    assert set(schema) == {
        "_qa_run_id",
        "_qa_loaded_at",
        "id",
        "amount",
        "shape",
        "items",
        "late",
    }
    assert schema["amount"] == "BIGINT"
    assert schema["shape"].startswith("STRUCT(")
    assert schema["items"] == "BIGINT[]"
    assert actual == [
        (2, 3, "two", None, [1], None),
        (3, 4, None, True, [2, 3], None),
        (4, None, None, None, None, "present"),
    ]


def test_per_asset_config_selects_the_strategy_used_for_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class SelectedSchemaConfig(SchemaConfig):
        pass

    native_config = AssquackConfig(home=tmp_path)
    selected_config = AssquackConfig(
        home=tmp_path, schema=SelectedSchemaConfig(replace="current_run")
    )

    class TextIdStrategy:
        def resolve(self) -> list[ProjectionSpec]:
            return [ProjectionSpec("id", "VARCHAR")]

    def select_strategy(
        config: SchemaConfig,
        connection: duckdb.DuckDBPyConnection,
        fragments: Callable[[], list[FragmentFile]],
        reader: JsonReadRecovery | None = None,
    ) -> SchemaStrategy:
        if isinstance(config, SelectedSchemaConfig):
            return TextIdStrategy()
        return replace_schema_strategy(config, connection, fragments, reader)

    # Substitute a policy at the internal extension point without adding an
    # unsupported public setting. Its output must reach the published table.
    monkeypatch.setattr(
        importlib.import_module("assquack._storage.schemas"),
        "replace_schema_strategy",
        select_strategy,
    )

    @asset(table="main.native_asset")
    async def native_asset() -> list[dict[str, int]]:
        return [{"id": 1}]

    @asset(table="main.selected_asset")
    async def selected_asset() -> list[dict[str, int]]:
        return [{"id": 2}]

    asyncio.run(native_asset(assquack_config=native_config))
    asyncio.run(selected_asset(assquack_config=selected_config))
    with inspect_database(native_config) as connection:
        assert connection.execute("SELECT id FROM main.native_asset").fetchall() == [
            (1,)
        ]
        assert connection.execute("SELECT id FROM main.selected_asset").fetchall() == [
            ("2",)
        ]


def test_fragment_partition_names_do_not_replace_source_fields(tmp_path: Path) -> None:
    @asset(table="main.source_partition_fields")
    async def source() -> list[dict[str, str]]:
        return [{"asset": "source-asset", "run_id": "source-run"}]

    config = AssquackConfig(home=tmp_path)
    asyncio.run(source(assquack_config=config))
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT asset, run_id FROM main.source_partition_fields"
        ).fetchall() == [("source-asset", "source-run")]


@pytest.mark.parametrize("previous_success", [False, True])
def test_failed_publication_rolls_back_table_and_success_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    previous_success: bool,
) -> None:
    rows: list[dict[str, object]] = [{"id": 1, "original": "published"}]

    @asset(table="main.safe_replacement")
    async def source() -> list[dict[str, object]]:
        return rows

    config = AssquackConfig(home=tmp_path)
    first = asyncio.run(source(assquack_config=config)) if previous_success else None
    rows[:] = [{"id": 2, "replacement": "unpublished"}]

    # Fail after the table swap, inside the publication transaction.
    def fail_success_write(*args: object, **kwargs: object) -> None:
        raise RuntimeError("synthetic metadata failure")

    with monkeypatch.context() as patch:
        patch.setattr(AssquackStore, "mark_run_successful", fail_success_write)
        with pytest.raises(RuntimeError, match="synthetic metadata failure"):
            asyncio.run(source(assquack_config=config))

    with inspect_database(config) as connection:
        statuses = connection.execute(
            "SELECT CASE WHEN materialized_at IS NOT NULL THEN 'success' WHEN"
            " contains(CAST(pipeline_status AS VARCHAR), 'failed') THEN "
            "'failed' ELSE 'running' END AS status, count(*) FROM "
            "assquack_meta.runs GROUP BY status"
        ).fetchall()
        assert dict(statuses) == (
            {"success": 1, "failed": 1} if previous_success else {"failed": 1}
        )
        if first is not None:
            assert connection.execute(
                "SELECT id, original, _qa_run_id FROM main.safe_replacement"
            ).fetchall() == [(1, "published", first.manifest.run_id)]
        else:
            assert connection.execute(
                """
                SELECT count(*) FROM information_schema.tables
                WHERE table_schema = 'main' AND table_name = 'safe_replacement'
                """
            ).fetchone() == (0,)

    recovered = asyncio.run(source(assquack_config=config))
    recovered_manifest = recovered.manifest
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT id, replacement, _qa_run_id FROM main.safe_replacement"
        ).fetchall() == [(2, "unpublished", recovered_manifest.run_id)]


def test_schema_failure_preserves_published_table_and_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from assquack._storage.schemas import CurrentRunSchemaStrategy

    rows = [{"id": 1}]

    @asset(table="main.inference_failure")
    async def source() -> list[dict[str, int]]:
        return rows

    config = AssquackConfig(home=tmp_path)
    first = asyncio.run(source(assquack_config=config))
    rows[:] = [{"id": 2}]

    def fail_resolve(self: CurrentRunSchemaStrategy) -> list[ProjectionSpec]:
        raise RuntimeError("synthetic inference failure")

    with monkeypatch.context() as patch:
        patch.setattr(CurrentRunSchemaStrategy, "resolve", fail_resolve)
        with pytest.raises(RuntimeError, match="synthetic inference failure"):
            asyncio.run(source(assquack_config=config))

    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT id, _qa_run_id FROM main.inference_failure"
        ).fetchall() == [(1, first.manifest.run_id)]
        assert connection.execute(
            "SELECT count(*) FROM assquack_meta.runs WHERE materialized_at IS"
            " NULL AND contains(CAST(pipeline_status AS VARCHAR), 'failed')"
        ).fetchone() == (1,)

    asyncio.run(source(assquack_config=config))
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT id FROM main.inference_failure"
        ).fetchall() == [(2,)]


def test_new_catalog_has_only_active_metadata_tables(tmp_path: Path) -> None:
    @asset(table="main.catalog_check")
    async def source() -> list[dict[str, int]]:
        return [{"id": 1}]

    config = AssquackConfig(home=tmp_path)
    asyncio.run(source(assquack_config=config))
    with inspect_database(config) as connection:
        assert connection.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'assquack_meta' ORDER BY table_name"
        ).fetchall() == [
            ("assets",),
            ("exports",),
            ("requests",),
            ("runs",),
        ]
