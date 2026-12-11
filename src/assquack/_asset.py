from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import duckdb

from assquack._exports.destinations import ExportDestination
from assquack._manifest import AssquackManifest
from assquack._query import execute_query, query_dataframe
from assquack._storage.tables import TableReference, table_exists
from assquack._store import AssquackStore


@dataclass(frozen=True, slots=True)
class AssquackAsset:
    """Handle to the maintained table, not a frozen copy of one run's output."""

    store: AssquackStore
    table: TableReference
    name: str

    @property
    def manifest(self) -> AssquackManifest:
        manifest = self.store.manifest(self.table)
        if manifest is None:
            raise LookupError("The table has no current Assquack publication.")
        return manifest

    async def query(
        self,
        sql: str | None = None,
        params: Sequence[object] | Mapping[str, object] | None = None,
    ) -> duckdb.DuckDBPyRelation:
        return execute_query(self.store.config, self.table, sql, params)

    def to_df(self) -> Any:
        return query_dataframe(self.store.config, self.table)

    def exists(self) -> bool:
        """Check that the maintained table has a successful current publication."""
        with self.store.connection() as connection:
            return (
                table_exists(
                    connection, replace(self.table, catalog_name=self.store.catalog)
                )
                and self.store.manifest(self.table) is not None
            )

    def export(self, destination: str | ExportDestination) -> str | list[str]:
        from assquack._exports.operations import export_asset

        return export_asset(self, destination)
