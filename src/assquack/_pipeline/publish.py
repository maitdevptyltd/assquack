from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Protocol

import duckdb

from assquack._run import AssquackRun
from assquack._storage.tables import TableReference, create_schema


class PublicationStrategy(Protocol):
    def publish(
        self,
        connection: duckdb.DuckDBPyConnection,
        *,
        target: TableReference,
        staging: TableReference,
    ) -> None: ...


class ReplacePublicationStrategy:
    """Replace the table and publication metadata in the caller's transaction."""

    def publish(
        self,
        connection: duckdb.DuckDBPyConnection,
        *,
        target: TableReference,
        staging: TableReference,
    ) -> None:
        create_schema(connection, target.schema_name, target.catalog_name)
        shaped_table = staging.sql
        connection.execute(
            f"""
            CREATE OR REPLACE TABLE
                {target.sql} AS
            SELECT *
            FROM {shaped_table}
            """
        )


_STRATEGIES: Mapping[str, Callable[[], PublicationStrategy]] = MappingProxyType(
    {"replace": ReplacePublicationStrategy}
)


def publication_strategy(mode: str) -> PublicationStrategy:
    """Construct the declared mode's strategy from the framework-owned registry."""
    try:
        factory = _STRATEGIES[mode]
    except KeyError:
        raise ValueError(f"Unsupported materialization mode: {mode!r}") from None
    return factory()


def publish(run: AssquackRun) -> None:
    """Replace the table and publication metadata inside the pipeline transaction."""
    run.storage.check_asset_name(run.request.table, run.request.asset_name)
    run.published_row_count = run.storage.publish(
        run.artifact,
        run.request.table,
        mode=run.request.mode,
        run_id=run.id,
        duration_ms=run.duration_ms,
    )
