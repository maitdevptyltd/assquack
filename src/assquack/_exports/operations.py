from __future__ import annotations

import logging
from dataclasses import replace
from time import perf_counter
from typing import TYPE_CHECKING

import duckdb

from assquack._errors import ExportError
from assquack._exports.destinations import ExportDestination, FileSystemDestination
from assquack._exports.models import ExportTarget
from assquack._exports.resolution import resolve_exports
from assquack._storage.database import database_catalog, database_operation
from assquack._storage.tables import TableReference
from assquack._store import AssquackStore

if TYPE_CHECKING:
    from assquack._asset import AssquackAsset

_LOGGER = logging.getLogger(__name__)


def export_asset(
    result: AssquackAsset, destination: str | ExportDestination
) -> str | list[str]:
    """Resolve a manual target, then coordinate writing and manifest recording."""
    declaration = destination if isinstance(destination, str) else None
    configured = (
        FileSystemDestination(base_uri=str(result.store.config.home / "exports"))
        if isinstance(destination, str)
        else destination
    )
    with resolve_exports(declaration, result.name, configured) as exports:
        with database_operation(result.store.config) as connection:
            catalog = database_catalog(result.store.config)
            metadata = result.store
            table = replace(result.table, catalog_name=catalog)
            publication = metadata.manifest(table)
            if publication is None:
                raise ExportError(
                    "The table has no current Assquack publication to export."
                )
            write_exports(
                connection,
                metadata,
                table,
                exports,
                request_id=publication.request_id,
                run_id=publication.run_id,
                row_count=publication.published_row_count,
            )
        uris = [target.resolved_uri for _, target in exports]
        return uris[0] if len(uris) == 1 else uris


def write_exports(
    connection: duckdb.DuckDBPyConnection,
    metadata: AssquackStore,
    source: TableReference,
    exports: tuple[tuple[ExportDestination, ExportTarget], ...],
    *,
    request_id: str,
    run_id: str,
    row_count: int,
    skip_completed: bool = False,
) -> None:
    """Record each successful output so retries preserve partial progress."""
    for index, (destination, target) in enumerate(exports, start=1):
        # Target positions distinguish outputs without exposing URI credentials.
        context = (index, len(exports), target.format, request_id, source.sql, run_id)
        if skip_completed and metadata.has_export(
            run_id, target.resolved_uri, target.destination_fingerprint
        ):
            _LOGGER.info(
                "Export %d/%d skipped (recorded): %s request=%s "
                "table=%s publication=%s",
                *context,
            )
            continue
        started = perf_counter()
        _LOGGER.info(
            "Export %d/%d started [format=%s request=%s table=%s publication=%s]",
            *context,
        )
        destination.export(connection, source, target)
        metadata.record_export(
            run_id=run_id,
            alias=target.alias,
            uri=target.logical_uri,
            resolved_uri=target.resolved_uri,
            destination_fingerprint=target.destination_fingerprint,
            format_name=target.format,
            options=target.options,
        )
        _LOGGER.info(
            "Export %d/%d completed: %s request=%s table=%s "
            "publication=%s rows=%d ms=%d",
            *context,
            row_count,
            int((perf_counter() - started) * 1000),
        )
