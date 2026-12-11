# Assquack Storage Model

Date: 2026-09-10

## Position

Assquack uses embedded DuckDB as its primary storage engine. The MVP write
target is a native `.duckdb` database file on a local writable filesystem path.
Bounded NDJSON fragments live beside the database as local working and diagnostic
evidence while DuckDB builds the typed asset table.

The primary database file is not an object-storage artifact. Do not use ABFSS,
ADLS, or another remote object-store path as the mutable primary location for a
`.duckdb` file. Object storage remains part of the storage architecture for
source reads, Parquet exports, run snapshots, recovery backups, and compatibility
with existing lake conventions.

## Database Path

The zero-configuration database path is relative to the process's current
working directory:

```text
<current-working-directory>/assquack.duckdb
```

`ASSQUACK_HOME` or direct `AssquackConfig` values override that default for
deployments and exceptional runtimes.

Asset authors should not choose database placement in the asset decorator for
the common case. Runtime and project configuration own placement through
`AssquackConfig`, environment variables, or a Hydra adapter.

Example configuration:

```yaml
assquack:
  home: ${oc.env:ASSQUACK_HOME,.}
  database_path: ${assquack.home}/assquack.duckdb
  duckdb:
    temp_directory: ${oc.env:DUCKDB_TEMP_DIRECTORY,${assquack.home}/tmp}
    extensions:
      - json
      - parquet
      - azure
      - postgres
  exports:
    base_uri: abfss://lake/exports/assquack
```

Asset use or explicit `config.attach()` creates this default without extra
configuration. Import alone creates no disk database unless `ASSQUACK_HOME` or
`ASSQUACK_DATABASE_PATH` is present; see [initialization](configuration.md#core-paths).
Deployments must provide writable paths for any configured database home and
DuckDB temp directory. Database placement comes from configuration. The resolved
database path contributes to request identity.

## Concurrency

Assquack attaches configured files to one actual DuckDB default connection using
public `attachment_name` catalogs. Asset tables, staging tables and metadata use
fully qualified catalog/schema/table references. Each publication transaction
writes one destination database, including its successful run and asset metadata.

Each store attaches and initializes its destination when created. Its later
operations reuse that attached connection under the shared lock rather than
repeating attachment setup. New stores and explicit attachment requests still
check database names, paths and shared engine settings.

A process-wide reentrant lock protects complete synchronous database operations,
including BEGIN through COMMIT or ROLLBACK. Source functions and generators run
outside it, so awaited child assets and concurrent async captures can progress.
Active runs are tracked by destination and run ID, preventing recovery from marking
another live capture abandoned. Capture completion order determines publication
order when two runs target the same table. The last successful publication replaces
the entire table, even when the runs belong to different assets. The lock prevents
overlapping database writes; it does not reserve a table for one asset. See
[multiple assets writing to the same table](developer-api.md#multiple-assets-writing-to-the-same-table)
for the effect on published data and retained fragments.

```mermaid
flowchart LR
  Sources[Async source capture] --> Fragments[Completed NDJSON]
  Fragments --> Lock[Shared connection lock]
  Lock --> Stage[Qualified staging table]
  Stage --> Transaction[One destination transaction]
  Transaction --> Published[Table and metadata committed]
```

No per-task connection or long-lived read-only transaction is created. Native
relations remain lazy and may see subsequent replacements; see
[query lifetime](developer-api.md#results-and-lifetime). The default connection and
its attachment file handles live for the process lifetime. This is a single-process
writer model, not support for alternating external writers between asset runs.
DuckDB enforces file ownership across processes. Direct concurrent multi-threaded
use of its global connection bypasses Assquack's coordination and is unsupported.

## Internal Schemas

Assquack reserves the `assquack_meta` schema for system metadata. The distinct
name avoids colliding with the `assquack` catalog that DuckDB derives from the
default `assquack.duckdb` filename. Assquack also reserves a staging schema for
run-local typed candidate tables, recommended as `assquack_stage`. User asset
tables should live in sanitized asset schemas and tables chosen from asset
metadata and bound arguments.

Reserved schema purposes:

```text
assquack_meta   system metadata tables
assquack_stage  typed candidate tables for active runs
<asset_schema>  durable user-facing asset tables and views
```

## System Tables

The MVP metadata catalog is stored inside the same DuckDB database file as the
asset tables. Bootstrap creates the `assquack_meta` schema and the following
tables.

```mermaid
erDiagram
  ASSETS ||--o{ REQUESTS : identifies
  ASSETS ||--o{ RUNS : records
  REQUESTS ||--o{ RUNS : executes
  RUNS ||--o{ EXPORTS : writes
  RUNS ||--o{ ASSETS : latest_publication
```

`assets` stores each dataset's derived ID, unique name, unique schema/table,
latest publication pointer and last-used config. `requests` links callable inputs
to that asset. `runs` records each execution, including cache hits, with its own
configuration and stage diagnostics. `exports` records completed external writes
against the publishing run. See [identity derivation](asset-identity.md).
There is no manifest table: `AssquackStore.manifest()` assembles the public
manifest from these records.

Export records retain their logical URI, resolved URI and destination fingerprint.
The fingerprint distinguishes exports made with different resolved settings without
storing captured authentication inputs. See
[export fingerprints](exports.md#why-destinations-need-fingerprints).

### Metadata DDL

The current schema is defined in [catalog.py](../src/assquack/_storage/catalog.py).
The following omits only the configured database qualifier:

```sql
CREATE TABLE assquack_meta.assets (
    asset_id VARCHAR PRIMARY KEY,
    asset_name VARCHAR NOT NULL UNIQUE,
    schema_name VARCHAR NOT NULL,
    table_name VARCHAR NOT NULL,
    latest_published_run_id VARCHAR,
    config JSON NOT NULL,
    UNIQUE (schema_name, table_name)
);

CREATE TABLE assquack_meta.requests (
    request_id VARCHAR PRIMARY KEY,
    asset_id VARCHAR NOT NULL,
    operation_name VARCHAR NOT NULL,
    definition_signature VARCHAR,
    materialization_mode VARCHAR NOT NULL,
    first_materialized_at TIMESTAMPTZ,
    last_materialized_at TIMESTAMPTZ
);

CREATE TABLE assquack_meta.runs (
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
);

CREATE TABLE assquack_meta.exports (
    export_id VARCHAR PRIMARY KEY,
    run_id VARCHAR NOT NULL,
    alias VARCHAR,
    uri VARCHAR NOT NULL,
    resolved_uri VARCHAR NOT NULL,
    destination_fingerprint VARCHAR NOT NULL,
    format VARCHAR NOT NULL,
    options_json JSON,
    file_details JSON NOT NULL DEFAULT '{}',
    created_at TIMESTAMPTZ NOT NULL
);
```

### Run stages and current publications

`pipeline_status` contains resolve, materialize, stage, publish, export and
cleanup entries. Each has a status; failed stages include their error type and
message. Any failed stage makes the execution fail. Publication success is saved
with the table and asset pointer in one transaction, so a later export or cleanup
failure does not invalidate committed data.

Cache-hit calls have independent diagnostic run rows. They skip materialize,
stage and publish, retain the original publication pointer and do not renew TTL.
Export records still reference the run that published the exported data.

Fragment and staging availability is checked against actual directories and
DuckDB tables. There are no ownership or pruning flags in run metadata.
Incompatible pre-release databases fail clearly; no migration or deletion occurs.

## Asset Tables

`assquack_meta.requests.first_materialized_at` and `last_materialized_at` are
nullable `TIMESTAMPTZ` publication dates. Both remain null until the first
successful publication. The first date stays fixed; the last advances on each
successful publication, using the same timestamp as `runs.materialized_at`.
Registration, cache hits, and failed attempts do not advance either date.
Run attempts and their status belong in `assquack_meta.runs`. An export failure
after publication does not undo the table or its publication dates.

Asset IDs hash the asset name and resolved schema/table. Request IDs hash that
asset ID with the function identity, defaulted arguments, operation name and mode.
All asset/request/run IDs use MD5 hexadecimal strings of 32 characters. Database
path and runtime config do not contribute; see [identity derivation](asset-identity.md).

The current table is the user-facing table queried by `AssquackAsset.query()`
and exported to Parquet when exports are enabled. For MVP `replace` mode,
materialization builds staging tables first, then swaps or replaces the current
table inside a DuckDB transaction.

Near-term modes can reuse the same table model:

- `append` adds rows with run metadata and may expose a current view;
- `merge` requires key columns and upserts into the current table;
- `snapshot` retains historical rows or per-run tables and exposes current or
  latest views.

## Local Fragments And Candidate Tables

Every fresh materialization writes JSON-shaped source rows to:

```text
<fragment-directory>/database_id=<database-id>/asset=<safe-asset-name>/request_id=<request-id>/run_id=<run-id>/fragment=<number>.ndjson
```

The configured fragment directory defaults beside the database. A database ID
derived from its normalized absolute file path separates databases sharing that
directory. Names make folders readable; request and run IDs distinguish captures. This is local ingestion storage,
independent of export aliases. No old-path migration or compatibility is provided.
Fragments complete through atomic rename before reading. The configured byte-size
target never splits a whole record.

DuckDB's native JSON reader scans the complete fragment set and builds a typed
candidate table in `assquack_stage`. The current asset table is updated only
after the candidate is ready to commit.

Inferred types are preserved, including `JSON` for heterogeneous columns.
Future explicit `VARIANT` payload retention is separate from this inference policy.
Retention defaults to one successful and three failed staging tables, and zero
successful and three failed fragment sets per destination table, shared across
request identities. All four counts are [configurable](configuration.md#fragment-retention). Each run
records its asset ID and selected config snapshot. Cleanup reads original absolute
fragment roots from each run's config, so later configuration changes do not
redirect deletion. It lists remaining fragment run folders and matches them to
eligible catalog records; it does not probe each historical run path. Skipped
materializations are excluded. Only existing directories or staging tables count
toward allowances. Names and table locations come from the linked asset record.

Config snapshots contain resolved storage paths and omit private destination
runtime state. Config changes warn and update assets.config; each run keeps its
own snapshot. Existing shared-engine constraints still apply to DuckDB settings.

See [cleanup rules](materialization-lifecycle.md#fragment-retention-and-interrupted-runs).

## Reserved Metadata Columns

Assquack reserves `_qa_` column names for framework metadata. User asset tables
should include the relevant subset of these columns:

```text
_qa_run_id
_qa_loaded_at
_qa_source_uri
_qa_source_hash
_qa_payload
_qa_raw_json
```

Column meanings:

- `_qa_run_id`: materialization run that loaded the row;
- `_qa_loaded_at`: timestamp when Assquack loaded the row;
- `_qa_source_uri`: optional source URI or export/source reference;
- `_qa_source_hash`: optional hash for source or row provenance;
- `_qa_payload`: future optional semi-structured payload retention using `VARIANT`;
- `_qa_raw_json`: optional lossless text retention for explicit audit needs.

`_qa_payload` is an optional durable representation for unknown or volatile
nested payloads. DuckDB's native JSON reader and JSON functions use the local
fragments for schema inference; a whole-row `VARIANT` is not required in every
current table.

## Exports And Object Storage

ADLS and ABFSS paths are export and integration targets, not the mutable primary
database location. Use object storage for:

- current-state Parquet exports;
- run snapshot exports;
- recovery backups of local database files;
- source data reads;
- compatibility with existing datalake conventions.

`assquack_meta.exports` records each exported artifact with its publishing run, logical
URI, resolved URI, destination fingerprint, format, writer options, empty file_details,
and creation timestamp. DuckDB is the export writer, using its Azure extension
for `abfss://` targets. A replacement filesystem writer is outside the current
scope.

## Future Shared Storage

If Assquack needs shared multi-process or multi-host write semantics, the target
future architecture is DuckLake with a PostgreSQL catalog and ADLS-backed data
files. That model keeps DuckDB-compatible table access while moving shared
catalog coordination out of a single mutable `.duckdb` file.

The DuckDB Postgres extension remains useful for reading from or writing to
PostgreSQL sources and sinks. It should not be treated as storing a DuckDB
database inside PostgreSQL.

## Related Docs

- [Configuration](configuration.md): how the database path and DuckDB settings
  are resolved.
- [Developer API](developer-api.md): how declared asset names and paths seed
  identity without exposing storage placement.
- [Materialization Lifecycle](materialization-lifecycle.md): how local fragments
  become a candidate and then the current table.
- [Schema Inference](schema-inference.md): how schema evidence is stored and
  promoted.
- [Exports](exports.md): why object storage is an output surface, not the
  mutable source of truth.
- [Roadmap](roadmap.md): future shared-storage exploration.
