from __future__ import annotations

import json
import logging
from collections.abc import Generator, Mapping
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import uuid4

import duckdb

from assquack._config import AssquackConfig
from assquack._errors import AssetNameConflictError
from assquack._manifest import AssquackManifest, ExportRecord
from assquack._storage.database import (
    connection_operation,
    database_catalog,
    database_operation,
    transaction,
)
from assquack._storage.records import FragmentRunRecord, RequestRecord
from assquack._storage.sql import quote_identifier
from assquack._storage.tables import TableReference

if TYPE_CHECKING:
    from assquack._artifact import AssquackArtifact
    from assquack._request import AssquackRequest
    from assquack._run import AssquackRun

_LOGGER = logging.getLogger(__name__)


def _config_snapshot(config: AssquackConfig) -> dict[str, Any]:
    snapshot = config.model_dump(mode="json", by_alias=True)
    snapshot["home"] = str(config.home.resolve())
    snapshot["database_path"] = str(config.resolved_database_path.resolve())
    # Save the full folder path used by this run in its config JSON. If the
    # configured folder changes later, cleanup must still use this saved path
    # to find the files; changing the configuration does not move them.
    snapshot["ingestion"]["fragment_directory"] = str(
        config.resolved_fragment_directory.resolve()
    )
    snapshot["duckdb"]["temp_directory"] = str(config.resolved_temp_directory.resolve())
    return snapshot


def _changed_settings(
    previous: Mapping[str, Any], current: Mapping[str, Any], prefix: str = ""
) -> list[str]:
    changed: list[str] = []
    for key in sorted(previous.keys() | current.keys()):
        path = f"{prefix}.{key}" if prefix else key
        before, after = previous.get(key), current.get(key)
        if isinstance(before, dict) and isinstance(after, dict):
            changed.extend(
                _changed_settings(
                    cast(Mapping[str, Any], before),
                    cast(Mapping[str, Any], after),
                    path,
                )
            )
        elif before != after:
            changed.append(path)
    return changed


class AssquackStore:
    """Storage and metadata operations for the maintained assets in one database."""

    def __init__(self, config: AssquackConfig) -> None:
        self.config = config
        with database_operation(config) as connection:
            self._connection = connection
            self.catalog = database_catalog(config)
        self._schema = f"{quote_identifier(self.catalog)}.assquack_meta"

    @contextmanager
    def connection(self) -> Generator[duckdb.DuckDBPyConnection, None, None]:
        # Construction already attached this store's database and initialized its
        # metadata. Later operations need the shared lock, not another round of
        # attachment and engine-setting checks. Attachments live for the process.
        with connection_operation(self.catalog):
            yield self._connection

    def transaction(self) -> AbstractContextManager[duckdb.DuckDBPyConnection]:
        return transaction(self._connection)

    def stage(self, artifact: AssquackArtifact, run_id: str) -> None:
        from assquack._pipeline.stage import create_shaped_staging
        from assquack._storage.json_reader import JsonReadRecovery
        from assquack._storage.schemas import replace_schema_strategy

        assert artifact.staging_table is not None
        reader = JsonReadRecovery()
        with self.connection() as connection:
            projections = replace_schema_strategy(
                self.config.schema, connection, lambda: artifact.fragments, reader
            ).resolve()
            create_shaped_staging(
                connection,
                artifact.staging_table,
                artifact.fragments,
                projections,
                run_id,
                reader,
            )

    def publish(
        self,
        artifact: AssquackArtifact,
        target: TableReference,
        *,
        mode: str,
        run_id: str,
        duration_ms: int,
    ) -> int:
        from assquack._pipeline.publish import publication_strategy

        assert artifact.staging_table is not None
        with self.connection() as connection:
            publication_strategy(mode).publish(
                connection, target=target, staging=artifact.staging_table
            )
            count = connection.execute(f"SELECT count(*) FROM {target.sql}").fetchone()
            assert count is not None
            published_row_count = int(count[0])
            self.mark_run_successful(
                run_id,
                duration_ms=duration_ms,
                published_row_count=published_row_count,
                incoming_row_count=artifact.row_count,
            )
            self.record_publication(target, run_id)
            return published_row_count

    def cleanup(self, table: TableReference, current_run_id: str | None = None) -> None:
        from assquack._storage.retention import prune_fragments, prune_staging

        with self.connection():
            prune_staging(self, table, self.config.retention, current_run_id)
            prune_fragments(self, table, self.config.retention, current_run_id)

    def check_asset_name(self, table: TableReference, name: str) -> None:
        row = self._connection.execute(
            f"SELECT asset_name FROM {self._schema}.assets "
            "WHERE schema_name = lower(?) AND table_name = lower(?)",
            [table.schema_name, table.table_name],
        ).fetchone()
        if row is not None and row[0] != name:
            raise AssetNameConflictError(
                f"Table '{table.schema_name}.{table.table_name}' "
                "is registered as asset "
                f"{row[0]!r}, but this definition specifies {name!r}. "
                f"Use name={row[0]!r} and operation_name={name!r} "
                "for another operation."
            )
        other = self._connection.execute(
            f"SELECT schema_name, table_name FROM {self._schema}.assets "
            "WHERE asset_name = ?",
            [name],
        ).fetchone()
        if other is not None and other != (
            table.schema_name.lower(),
            table.table_name.lower(),
        ):
            raise AssetNameConflictError(
                f"Asset name {name!r} is already registered to {other[0]}.{other[1]}."
            )

    def register_asset(self, request: AssquackRequest) -> None:
        self.check_asset_name(request.table, request.asset_name)
        snapshot = _config_snapshot(request.config)
        row = self._connection.execute(
            f"SELECT config FROM {self._schema}.assets WHERE asset_id = ?",
            [request.asset_id],
        ).fetchone()
        if row is not None:
            changed = _changed_settings(json.loads(row[0]), snapshot)
            if changed:
                # Log names only; destination settings may contain credentials.
                _LOGGER.warning(
                    "Configuration changed for asset %s: %s",
                    request.asset_name,
                    ", ".join(changed),
                )
        self._connection.execute(
            f"""
                INSERT INTO {self._schema}.assets (asset_id, asset_name,
                schema_name, table_name, config)
            VALUES (?, ?, lower(?), lower(?), ?)
            ON CONFLICT (asset_id) DO UPDATE SET config = excluded.config
        """,
            [
                request.asset_id,
                request.asset_name,
                request.table.schema_name,
                request.table.table_name,
                json.dumps(snapshot),
            ],
        )

    def save_request(self, request: RequestRecord) -> None:
        self._connection.execute(
            f"""
            INSERT INTO {self._schema}.requests
                (request_id, asset_id, operation_name,
                definition_signature, materialization_mode)
            VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (request_id) DO UPDATE SET
                definition_signature = excluded.definition_signature
        """,
            [
                request.request_id,
                request.asset_id,
                request.operation_name,
                request.definition_signature,
                request.materialization_mode,
            ],
        )

    def start_run(self, run: AssquackRun) -> None:
        self._connection.execute(
            f"""
            INSERT INTO {self._schema}.runs
                (run_id, request_id, asset_id, runtime, config, pipeline_status)
            VALUES (?, ?, ?, ?, ?, ?)
        """,
            [
                run.id,
                run.request.request_id,
                run.request.asset_id,
                run.runtime,
                json.dumps(_config_snapshot(run.config)),
                json.dumps(run.pipeline_status),
            ],
        )

    def save_run_state(self, run: AssquackRun) -> None:
        self._connection.execute(
            f"""
                UPDATE {self._schema}.runs SET pipeline_status = ?,
                duration_ms = ?, incoming_row_count = ?
            WHERE run_id = ?
        """,
            [
                json.dumps(run.pipeline_status),
                run.duration_ms,
                run.incoming_row_count,
                run.id,
            ],
        )

    def manifest(self, table: TableReference) -> AssquackManifest | None:
        with self.connection():
            row = self._connection.execute(
                f"""
                SELECT r.run_id, r.request_id, a.asset_name, q.operation_name,
                       CAST(r.materialized_at AS VARCHAR), r.published_row_count
                FROM {self._schema}.assets a
                JOIN {self._schema}.runs r ON r.run_id = a.latest_published_run_id
                JOIN {self._schema}.requests q ON q.request_id = r.request_id
                WHERE a.schema_name = lower(?) AND a.table_name = lower(?)
                    AND r.materialized_at IS NOT NULL
                    AND (r.pipeline_status ->> '$.publish.status') = 'success'
            """,
                [table.schema_name, table.table_name],
            ).fetchone()
            if row is None:
                return None
            exports = self._connection.execute(
                "SELECT export_id, uri, resolved_uri, format, "
                "CAST(created_at AS VARCHAR) "
                f"FROM {self._schema}.exports WHERE run_id = ? "
                "ORDER BY created_at, export_id",
                [row[0]],
            ).fetchall()
        return AssquackManifest(
            self.config.resolved_database_path,
            TableReference(table.schema_name, table.table_name, self.catalog),
            row[0],
            row[1],
            row[2],
            row[3],
            datetime.fromisoformat(row[4]),
            row[5],
            tuple(
                ExportRecord(
                    item[0],
                    item[1],
                    item[2],
                    item[3],
                    row[5],
                    datetime.fromisoformat(item[4]),
                )
                for item in exports
            ),
        )

    def record_publication(self, table: TableReference, run_id: str) -> None:
        self._connection.execute(
            f"UPDATE {self._schema}.assets SET latest_published_run_id = ? "
            "WHERE schema_name = lower(?) AND table_name = lower(?)",
            [run_id, table.schema_name, table.table_name],
        )

    def recover_interrupted_runs(
        self, table: TableReference, active_run_ids: tuple[str, ...] = ()
    ) -> None:
        # A process exit cannot finish its stage diagnostic. On the next call,
        # mark its unfinished stage failed without disturbing a committed table.
        rows = self._connection.execute(
            f"""
            SELECT r.run_id, r.pipeline_status FROM {self._schema}.runs r
            JOIN {self._schema}.assets a USING (asset_id)
            WHERE a.schema_name = lower(?) AND a.table_name = lower(?)
              AND (r.pipeline_status ->> '$.cleanup.status') IN ('unstarted', 'running')
              AND r.run_id NOT IN (SELECT unnest(?::VARCHAR[]))
        """,
            [table.schema_name, table.table_name, list(active_run_ids)],
        ).fetchall()
        for run_id, encoded in rows:
            statuses = json.loads(encoded)
            for result in statuses.values():
                if result["status"] == "running":
                    result.update(
                        status="failed",
                        error_type="InterruptedRun",
                        error_message="Interrupted before completion",
                    )
                elif result["status"] == "unstarted":
                    result["status"] = "skipped"
            statuses["cleanup"] = {
                "status": "failed",
                "error_type": "InterruptedRun",
                "error_message": "Interrupted before cleanup completed",
            }
            self._connection.execute(
                f"UPDATE {self._schema}.runs SET pipeline_status = ? WHERE run_id = ?",
                [json.dumps(statuses), run_id],
            )

    def _retention_runs(
        self, table: TableReference, current_run_id: str | None
    ) -> list[tuple[Any, ...]]:
        # Publication determines the success/failure allowance. A later export
        # failure does not turn published incoming data into failed materialization.
        return self._connection.execute(
            f"""
            SELECT r.run_id, r.request_id, a.asset_name,
                   r.config ->> '$.ingestion.fragment_directory',
                   r.materialized_at IS NOT NULL AS published
            FROM {self._schema}.runs r JOIN {self._schema}.assets a USING (asset_id)
            WHERE a.schema_name = lower(?) AND a.table_name = lower(?)
                AND (r.pipeline_status ->> '$.materialize.status') != 'skipped'
                AND (r.run_id = ? OR (r.pipeline_status ->>
                '$.cleanup.status') IN ('success', 'failed'))
                ORDER BY coalesce(r.materialized_at, r.runtime) DESC,
                r.runtime DESC, r.run_id DESC
        """,
            [table.schema_name, table.table_name, current_run_id],
        ).fetchall()

    def find_obsolete_fragment_runs(
        self,
        table: TableReference,
        successful_runs: int,
        failed_runs: int,
        current_run_id: str | None = None,
    ) -> list[FragmentRunRecord]:
        from assquack._storage.fragment_writer import fragment_run_directory
        from assquack._storage.retention import existing_fragment_directories

        candidates: dict[Path, tuple[FragmentRunRecord, bool]] = {}
        for run_id, request_id, name, root, published in self._retention_runs(
            table, current_run_id
        ):
            record = FragmentRunRecord(run_id, request_id, name, Path(root))
            directory = fragment_run_directory(record.root, name, request_id, run_id)
            candidates[directory] = (record, published)

        # List the remaining folders once, then apply catalog ordering only to
        # runs that still have fragments. Pruned history needs no existence probes.
        existing = existing_fragment_directories(candidates)
        kept = {True: 0, False: 0}
        limits = {True: successful_runs, False: failed_runs}
        obsolete: list[FragmentRunRecord] = []
        for directory, (record, published) in candidates.items():
            if directory not in existing:
                continue
            kept[published] += 1
            if kept[published] > limits[published]:
                obsolete.append(record)
        return obsolete

    def prune_staging(
        self,
        table: TableReference,
        successful_runs: int,
        failed_runs: int,
        current_run_id: str | None = None,
    ) -> None:
        existing = {
            row[0]
            for row in self._connection.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_catalog = ? AND table_schema = 'assquack_stage'",
                [self.catalog],
            ).fetchall()
        }
        kept = {True: 0, False: 0}
        limits = {True: successful_runs, False: failed_runs}
        for run_id, _, _, _, published in self._retention_runs(table, current_run_id):
            name = f"shaped_{run_id}"
            if name not in existing:
                continue
            kept[published] += 1
            if kept[published] > limits[published]:
                staging = TableReference("assquack_stage", name, self.catalog)
                self._connection.execute(f"DROP TABLE {staging.sql}")

    def has_export(
        self, run_id: str, resolved_uri: str, destination_fingerprint: str
    ) -> bool:
        row = self._connection.execute(
            f"""
            SELECT count(*) FROM {self._schema}.exports
            WHERE run_id = ? AND resolved_uri = ? AND destination_fingerprint = ?
        """,
            [run_id, resolved_uri, destination_fingerprint],
        ).fetchone()
        return bool(row and row[0])

    def mark_run_successful(
        self,
        run_id: str,
        *,
        duration_ms: int,
        published_row_count: int,
        incoming_row_count: int | None,
    ) -> None:
        self._connection.execute(
            f"""
            UPDATE {self._schema}.runs SET materialized_at = current_timestamp,
                duration_ms = ?, published_row_count = ?, incoming_row_count = ?
            WHERE run_id = ?
        """,
            [duration_ms, published_row_count, incoming_row_count, run_id],
        )
        self._connection.execute(
            f"""
            UPDATE {self._schema}.requests AS q
                SET first_materialized_at =
                coalesce(q.first_materialized_at, r.materialized_at),
                last_materialized_at = r.materialized_at
            FROM {self._schema}.runs AS r
            WHERE r.run_id = ? AND q.request_id = r.request_id
        """,
            [run_id],
        )

    def record_export(
        self,
        *,
        run_id: str,
        alias: str | None,
        uri: str,
        resolved_uri: str,
        destination_fingerprint: str,
        format_name: str = "parquet",
        options: dict[str, object] | None = None,
    ) -> None:
        self._connection.execute(
            f"""
            INSERT INTO {self._schema}.exports
                (export_id, run_id, alias, uri, resolved_uri, destination_fingerprint,
                 format, options_json, file_details, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{{}}', current_timestamp)
        """,
            [
                str(uuid4()),
                run_id,
                alias,
                uri,
                resolved_uri,
                destination_fingerprint,
                format_name,
                json.dumps(options or {}),
            ],
        )
