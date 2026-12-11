# Materialization Lifecycle

Assquack captures source rows in local NDJSON fragments, lets DuckDB infer a
combined schema across the completed fragment set, builds a typed candidate
table, and transactionally publishes that table as the current asset. Optional
exports happen afterwards.

The implementation follows five processing stages and a final cleanup stage. The
[architecture review](reviews/2026-11-06-architecture-and-run-flow.md) records the
design discussion; the [implementation phase](epics/01-mvp/08-request-and-run-pipeline.md)
tracks validation and final choices.

## Lifecycle At A Glance

```mermaid
flowchart LR
  Request[Bind AssquackRequest at execution] --> Resolve
  Resolve -->|Fresh extraction| Materialize
  Materialize --> Stage
  Stage --> Publish
  Publish --> Export
  Resolve -->|Cached publication| Export
  Export --> Cleanup
  Cleanup --> Result[AssquackResult]
```

An awaited asset call creates an `AssquackRequest` when execution starts. It binds
supplied and previously bound arguments, applies defaults, and selects the effective
configuration: call override, attached asset config or defaults. Arguments and
configuration retain their Python references. Request resolution completes before
registration. See [object boundaries](asset-concepts.md). Changes before execution apply;
producer argument mutations remain visible to the caller. The request fixes identity
and paths before producer execution. Keep configuration unchanged during an active
call; see [argument behaviour](developer-api.md#call-arguments-and-execution).

`AssquackRun` exists before cache lookup and holds execution state separately.
Resolve populates its identity, cache result and prepared `export_targets` in
place. Later stages read that same run; the coordinator retains export resources
in its `ExitStack` until cleanup finishes.

| Stage | Work | Recorded result |
| --- | --- | --- |
| Resolve | Register the asset/request/run, check cache and prepare exports. | Resolve status; missing export destination fails before ingestion. |
| Materialize | Stream producer output into fragments. | Materialize status and incoming count. |
| Stage | Infer types and load the staging table. | Stage status. |
| Publish | Replace the maintained table and update its publication. | Publish success, counts, time and pointer committed together. |
| Export | Write requested files. | Export status and a record for each completed output. |
| Cleanup | Apply retention and release export resources. | Cleanup status; failure fails the execution. |

`pipeline_status` holds these entries as JSON. Failed entries include
`error_type` and `error_message`; successful/skipped entries need no error fields.
Cleanup runs in finally even after an earlier failure. Both errors are retained
without replacing the original failure. Successful publication remains valid.

A cache hit creates its own diagnostic run row. Materialize, stage and publish
are skipped; exports reference the original publishing run and do not renew TTL.
The connection lock keeps the selected table stable through cache-hit exports.
Fresh producer execution holds no database lock across an await.

A cache-hit artifact has `cached=True` and no run ID, store, staging table or
fragments. Its `query()` returns `None` immediately, without database or file
access. `result.run_id` still identifies the reused publication. The query return
type is `duckdb.DuckDBPyRelation | None`; real artifacts continue to query only
retained staging. Supplying the cached artifact as input contributes no rows;
supplying the whole cached result reads its maintained asset.

## Operational Logging

Assquack uses standard Python loggers below `assquack`. The application owns
handlers, formatting and filtering. For a standalone script:

```python
import logging

logging.basicConfig(level=logging.INFO)
logging.getLogger("assquack").setLevel(logging.INFO)
```

At INFO, each call reports stage starts and completions, elapsed milliseconds,
cache hit/miss/disabled decisions, completed capture counts, committed publication,
export starts/completions/skips and overall completion after cleanup. A cache hit
explicitly says that materialization is skipped and includes both the current
invocation ID (`run`) and the reused publication ID (`publication`). No producer,
staging or publication work runs on that path. Export skips mean that Assquack
found a completed export manifest; they do not verify the external file contents.

Set the `assquack` logger to DEBUG for the reason behind a cache miss (no
publication, different request identity, missing table or expired publication) and
each completed fragment's index and row count. Any application handler must
also allow DEBUG. These details use existing execution state without extra
source queries. Pipeline records include the request identity, qualified table and
invocation ID once resolution has established them. Export records use the
publication ID and output position rather than destination URIs.

Producer return does not mean source extraction is finished: generators and lazy
DuckDB relations execute during capture. Stage-start messages show where work
began, but there is no periodic heartbeat or percentage progress during a long
producer call, native query, COPY or inference operation. Native fragment events
appear after COPY returns and each output is registered. Contention through
`database_operation` logs waiting and acquisition with catalog and elapsed time;
direct internal lock acquisitions, including native fragment capture, do not.

Publication completion is logged after its transaction commits. Later export
failure does not undo that publication. Failures retain their original traceback
and add stage, invocation, asset and table context. New progress messages exclude
row contents, bound arguments, SQL statements and credential-bearing paths.
Existing exception tracebacks remain unchanged and can contain details from
producer or third-party errors. Request-resolution failures propagate before registration and before a database
run row exists. Hard process termination cannot guarantee a final
failure or completion message.

## Storage Boundaries

Request registration leaves `first_materialized_at` and `last_materialized_at`
null until publication succeeds. The first date is set once; the last advances
on subsequent successful publications. Transaction rollback preserves the prior
table and both dates. Capture failures and cache hits leave them unchanged;
export failure after commit leaves the successful publication recorded. See
[asset metadata](storage-model.md#asset-tables).

The request carries the asset's declared mode into execution. The mode is validated before opening the database, and the asset metadata records
that same mode. Publish selects the framework-owned publication strategy. Only `replace` is
supported; unknown modes fail before cache lookup or source capture.

Run IDs use MD5 of the request ID, a colon and UTC execution-start timestamp:
`hashlib.md5(f"{request_id}:{runtime.isoformat()}".encode()).hexdigest()`.
Asset, request and run IDs are all 32 hexadecimal characters. See
[identity derivation](asset-identity.md) for their distinct inputs.

An identical pair or hash collision is rejected by the run primary key before
capture; it does not overwrite the existing run, fragments, or published table.
Database-specific fragment namespaces separate matching run IDs in different
databases. Directory creation does not add a separate collision check; see the
[reviewed decision](reviews/2026-12-10-fragment-path-collisions.md).
Cache-hit results identify the reused publication; the call has a separate diagnostic run record.

The three paths are independent:

- the fragment directory is local working and diagnostic storage;
- the `.duckdb` file contains canonical asset state and metadata;
- an export alias identifies an optional compatibility output.

By default, fragments live under
`fragments/database_id=<database-id>/asset=<safe-asset-name>/request_id=<request-id>/run_id=<run-id>/` beside the configured database.
Changing an export from local storage to ADLS does not move the fragments or
the database.

## Fragment Capture

`AssquackConfig.ingestion.fragment_target_mb` controls the target byte size of
each fragment. Python inputs stream one record at a time.
The Python writer counts serialized UTF-8 bytes including each newline, then completes
the fragment after a whole record reaches or exceeds the target. Oversized
records stay intact; capture never creates an empty trailing fragment. See
[Configuration](configuration.md#local-ingestion-fragments) for units and defaults.

The shared Python byte writer accepts mappings and iterables of mappings directly.
DuckDB relations use native serialization; pandas DataFrames, Arrow Tables and
RecordBatches first become relations and use that same writer. Optional pandas
and Arrow libraries are needed only for their corresponding objects.

Native capture writes JSON directly from a default-connection relation with
DuckDB COPY through a Python replacement scan. The scan binds the original
relation under a unique name checked against existing tables and views. It creates
no SQL view and performs no eager count or first-row probe. There is no temporary
Parquet, pandas, Arrow or Python row-conversion bridge. pandas and Arrow inputs become native
relations on the same default connection. Foreign-connection relations fail
explicitly before any data is copied.

COPY returns the files written by that chunk, so capture does not repeatedly list
fragments from earlier chunks. Assquack sorts those paths and counts each file's
records in bounded buffers before registering it.

COPY size targets are approximate and may be exceeded. Empty COPY files are
removed before fragment registration. Failed COPY output stays partial for normal
failed-run retention; it is never inference input. Retained native results stay
usable after capture. See [general queries](developer-api.md#general-database-queries).

Sync and async iterables dispatch each yielded item through its matching route,
including mixed batches. An `AssquackResult` is unwrapped to its asset. An `AssquackAsset` reads its maintained table without
cache lookup or reexecution. An `AssquackDefinition` executes normally (including its
cache preference), then follows the result route using the caller's configuration.
Asset authors decode HTTP responses themselves; direct response handling is not
supported. This 29 October approval supersedes earlier HTTP support and pending
pandas/Arrow routing notes in the [writer decisions](journal/2026-09-08-mvp-scope.md#fragment-writer-decisions-28-october-2026).

Nested assets, including dependencies awaited through child tasks, can publish
while the parent captures. No transaction or connection lock spans user source
execution. Each run has independent metadata and active-run tracking; publication
transactions are synchronous, serialized and confined to one database.

The asset's effective config selects its publication destination. General SQL
inside sources and generators uses DuckDB's current default and search path;
nested asset execution does not switch them. Failed sync/async generators close
in the consuming task so their cleanup runs before capture exits.
A failed or cancelled capture records failure without replacing
the previous table. Publication failure rolls back both table replacement and
successful metadata updates. Exports start after commit.

A fragment is first written with a `.partial` suffix. Assquack flushes and
renames it to `.ndjson` only when that fragment is complete. DuckDB receives an
explicit list of completed fragments; partial files are never inference input.
The run directory receives `_COMPLETE` only after source capture finishes.

For lazy DuckDB relations, write directly and delete any empty COPY output instead
of first executing `limit(1).fetchone()`. The
[empty-fragment benchmark](../benchmarks/empty-check-20261103/results.md) found
direct writing faster for nonempty aggregation/window queries and the million-row
empty scan/filter cases. Pre-checking won some small empty cases, so this is not
a universal speed claim. Direct writing avoids evaluating a nonempty source twice
and preserves the result of volatile queries. Already materialized pandas/Arrow
inputs retain their cheap empty checks.

**Hard requirement: no empty fragments, regardless of input type or writer.**
Empty inputs and empty batches produce no fragment files. Every completed
fragment must contain at least one record. If a native writer such as DuckDB
`COPY` creates empty output files, Assquack must delete those files before
registering completed fragments or marking capture complete. Empty files must
never enter fragment metadata or the schema-inference input list. An empty
extraction remains a valid replacement with zero fragments; `_COMPLETE` is a
run marker, not a fragment.

## Schema And Candidate Table

DuckDB's native JSON reader scans every completed fragment with full sampling,
field union, and nested inference enabled. The configured current-run strategy
resolves its columns without historical schema or detailed observations. Rules
live in [Schema Inference](schema-inference.md).

Fragment reads start with a 32 MiB DuckDB object-size setting. If DuckDB reports
an oversized JSON record, Assquack scans the completed fragments in bounded byte
buffers, measures the largest serialized record and retries the read once using
that size. Later reads in the run reuse the recovered setting. Normal reads need
no extra scan; recovery neither repeats extraction nor rewrites fragments. Other
read errors and a failed retry follow the usual failure behavior below.

The candidate table contains `_qa_run_id`, `_qa_loaded_at`, and the effective
typed columns. Source columns absent from the current extraction disappear. DuckDB-inferred types are preserved, including `JSON`. No schema history is stored
as part of this refactor.

## Transaction And Failure Behavior

Source capture and JSON scanning do not run inside the final publication
transaction. The short transaction replaces the stable current table and marks
the run published together, including the physical table's current-publication
record, so readers see either the previous asset or the new one.

On capture or inference failure, the previous current table remains valid and
the run is marked failed. Completed fragments and any partial fragment remain
local diagnostic evidence subject to retention.

### Fragment retention and interrupted runs

After each completed attempt, the default retention policy keeps one successful
and three failed staging tables, and zero successful and three failed fragment
sets. Requests writing to the same database, schema and table share each
allowance. Failed staging is retainable only if created. Request identity still
controls cache matching and identifies each run's inputs.

Configure all four counts through [RetentionPolicy](configuration.md#fragment-retention).
Zero removes that category after completion. Counts refer to runs, not files or
bytes. Incoming artifact queries use only the retained staging table. When staging
expires, `ArtifactExpiredError` is raised even if diagnostic fragments remain;
queries never reread fragments or repeat inference. Empty inputs still query their
real empty staging table. Run ID and row count remain available after expiry.
Artifact queries check whether the staging table still exists; other query errors retain their native types.

Successful runs are ordered by publication time, then runtime; failed attempts
by runtime. Run IDs break exact timestamp ties deterministically. A published run
whose export failed counts as successful for retention. With positive successful-run allowances, a failed refresh preserves the latest
successful retained inputs.
The published table, metadata and exports are never deleted by this policy.
Uncached retries extract afresh; valid cache-enabled retries reuse publication.

At the next call for the table, recovery marks interrupted runs across its request
identities as failed before cache lookup. It excludes process-local active runs,
including nested and concurrent captures and runs still exporting. A committed
publication stays successful if interruption happened during export. Cleanup runs
at invocation exit, using that invocation's retention settings. Definitions writing to the same asset share retention allowances. Changed settings warn and apply; they are not merged.
The connection lock protects recovery and cleanup; DuckDB's attachment ownership
excludes other process writers.

Each run records its asset ID and original config. Cleanup lists the remaining
run directories under saved fragment roots and matches them to eligible catalog
runs before applying retention ordering. Skipped materializations are excluded;
cache hits still recover and clean up earlier captures. Missing directories do
not consume slots, and unknown or active runs are not selected for deletion.
Failed deletion or resource release fails the cleanup stage and the execution;
it does not undo publication. No ownership or pruning flags are persisted.

Discovery lists each relevant asset location and its existing eligible request
folders once, rather than probing a path for every historical run. Empty request
folders left after pruning still need to be listed. Catalog queries still examine
run history, and matching in memory scales with eligible records; this change
reduces filesystem work rather than bounding all cleanup work independently of
history.

The policy applies to earlier runs recorded with the current metadata schema.
Older pre-release databases without the required run fields need a fresh database
path; Assquack reports the incompatibility and does not migrate or delete them.

An empty extraction is a valid replacement. Assquack publishes an empty table
with only `_qa_run_id` and `_qa_loaded_at`, even when a prior table had source
columns. It does not reuse historical schema.

## Export Phase

Exports read from the committed current table. An export failure can fail the
public call, but it does not roll back the successful table materialization.
The JSON publish entry remains successful; export or cleanup has its own failed
entry and error details. Any failed entry makes the overall execution fail.
Cache state is based on DuckDB metadata and the current table, not fragment or
export existence alone.

## Related Docs

- [Developer API](developer-api.md): asset calls that start materialization.
- [Schema Inference](schema-inference.md): native JSON inference and evidence.
- [Storage Model](storage-model.md): local and durable storage responsibilities.
- [Configuration](configuration.md): fragment and DuckDB settings.
- [Exports](exports.md): compatibility publication after materialization.


## Incoming Artifacts and Published Counts

`AssquackCollector` uses the existing writer and its incoming-row count. The run's
`AssquackArtifact` spans all completed fragments, even when file splitting differs
from producer page boundaries. Its typed staging table is retained independently from raw fragments. Defaults
keep the latest successful staging table and remove successful raw fragments.

The store measures `SELECT count(*)` from the final table after replacement and
inside the same transaction as publication metadata. That value becomes
`runs.published_row_count` and the manifest's `published_row_count`.
`runs.incoming_row_count` records capture instead. Unknown measurements remain
NULL after an early failure; empty completed captures record zero.

See [asset concepts](asset-concepts.md) for artifact access and lifetime. Staging retention supports inspection of incoming data now; implementing
append and merge remains separate work.
