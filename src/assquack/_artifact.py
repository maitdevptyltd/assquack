from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import duckdb

from assquack._errors import ArtifactExpiredError
from assquack._storage.fragment_writer import FragmentFile
from assquack._storage.tables import TableReference, table_exists

if TYPE_CHECKING:
    from assquack._store import AssquackStore


@dataclass
class AssquackArtifact:
    """One run's incoming data, queried through its retained typed staging table."""

    data: object = None
    fragments: list[FragmentFile] = field(default_factory=list[FragmentFile])
    store: AssquackStore | None = None
    run_id: str | None = None
    directory: Path | None = None
    row_count: int | None = None
    complete: bool = False
    cached: bool = False
    staging_table: TableReference | None = None

    async def query(
        self,
        sql: str | None = None,
        params: Sequence[object] | Mapping[str, object] | None = None,
    ) -> duckdb.DuckDBPyRelation | None:
        if self.cached:
            return None
        if not self.complete or self.store is None:
            raise ValueError("Collect the artifact before querying its stored data.")
        if self.staging_table is None:
            raise ValueError("Stage the artifact before querying its stored data.")
        with self.store.connection() as connection:
            if not table_exists(connection, self.staging_table):
                raise ArtifactExpiredError(
                    f"Staging data for run {self.run_id} is no longer available."
                )
            return connection.sql(
                f"FROM {self.staging_table.sql} " + (sql or ""), params=params
            )
