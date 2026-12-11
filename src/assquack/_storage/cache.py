from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import duckdb

if TYPE_CHECKING:
    from assquack._store import AssquackStore
from assquack._manifest import AssquackManifest
from assquack._storage.tables import TableReference, table_exists

_LOGGER = logging.getLogger(__name__)


def find_cached_run(
    connection: duckdb.DuckDBPyConnection,
    metadata: AssquackStore,
    *,
    request_id: str,
    table: TableReference,
    expiration: timedelta | None = None,
) -> AssquackManifest | None:
    latest = metadata.manifest(table)
    if latest is None:
        reason = "no current publication"
    elif latest.request_id != request_id:
        reason = "current publication belongs to another request identity"
    elif not table_exists(connection, table):
        reason = "published table is missing"
    elif expiration is not None and _is_expired(latest, expiration):
        reason = "publication expired"
    else:
        return latest
    _LOGGER.debug("Cache miss: %s [request=%s table=%s]", reason, request_id, table.sql)
    return None


def _is_expired(run: AssquackManifest, expiration: timedelta) -> bool:
    if expiration < timedelta(0):
        raise ValueError("Cache expiration cannot be negative.")
    if expiration == timedelta(0):
        return True

    materialized_at = run.last_updated_at
    if materialized_at.tzinfo is None:
        materialized_at = materialized_at.replace(tzinfo=UTC)
    return datetime.now(UTC) - materialized_at >= expiration
