from __future__ import annotations

import duckdb

from assquack._storage.sql import quote_identifier


def bootstrap_database(connection: duckdb.DuckDBPyConnection, catalog: str) -> None:
    prefix = quote_identifier(catalog)
    schema = f"{prefix}.assquack_meta"
    connection.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
    connection.execute(f"CREATE SCHEMA IF NOT EXISTS {prefix}.assquack_stage")

    # This pre-release schema deliberately has no compatibility migration. Check
    # before creating dependent tables so old data is left intact on rejection.
    existing = connection.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_catalog = ? AND table_schema = 'assquack_meta' "
        "AND table_name = 'runs'",
        [catalog],
    ).fetchall()
    if existing and "pipeline_status" not in {row[0] for row in existing}:
        raise ValueError(
            "This database has an incompatible Assquack metadata schema. "
            "Use a fresh database path; existing data has not been migrated."
        )

    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {schema}.assets (
            asset_id VARCHAR PRIMARY KEY,
            asset_name VARCHAR NOT NULL UNIQUE,
            schema_name VARCHAR NOT NULL,
            table_name VARCHAR NOT NULL,
            latest_published_run_id VARCHAR,
            config JSON NOT NULL,
            UNIQUE (schema_name, table_name)
        )
    """)
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {schema}.requests (
            request_id VARCHAR PRIMARY KEY,
            asset_id VARCHAR NOT NULL,
            operation_name VARCHAR NOT NULL,
            definition_signature VARCHAR,
            materialization_mode VARCHAR NOT NULL,
            first_materialized_at TIMESTAMPTZ,
            last_materialized_at TIMESTAMPTZ
        )
    """)
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {schema}.runs (
            run_id VARCHAR PRIMARY KEY,
            request_id VARCHAR NOT NULL,
            asset_id VARCHAR NOT NULL,
            runtime TIMESTAMPTZ NOT NULL,
            materialized_at TIMESTAMPTZ,
            duration_ms BIGINT,
            incoming_row_count BIGINT,
            published_row_count BIGINT,
            config JSON NOT NULL,
            pipeline_status JSON NOT NULL
        )
    """)
    connection.execute(f"""
        CREATE TABLE IF NOT EXISTS {schema}.exports (
            export_id VARCHAR PRIMARY KEY,
            run_id VARCHAR NOT NULL,
            alias VARCHAR,
            uri VARCHAR NOT NULL,
            resolved_uri VARCHAR NOT NULL,
            destination_fingerprint VARCHAR NOT NULL,
            format VARCHAR NOT NULL,
            options_json JSON,
            file_details JSON NOT NULL DEFAULT '{{}}',
            created_at TIMESTAMPTZ NOT NULL
        )
    """)
