# Asset Concepts

Assquack separates the instructions for producing data from the dataset that is
maintained in DuckDB. A definition can be copied with different arguments; several
requests can still publish to the same asset table.

## Objects

| Object | Responsibility |
| --- | --- |
| `AssquackDefinition` | Producer function, original templates, bound arguments and fluent options. |
| `AssquackRequest` | Fully resolved inputs, selected config, request identity and destinations for one call. |
| `AssquackRun` | Invocation progress, cache decision, artifact, timings and failures. |
| `AssquackCollector` | Streams producer output through the existing fragment writer. |
| `AssquackArtifact` | One run's incoming data, fragment evidence and retained staging reference. |
| `AssquackStore` | Database access, metadata, staging, publication and cleanup. |
| `AssquackManifest` | Current publishing run/request, table, publication time, total rows and recorded exports. |
| `AssquackAsset` | The maintained dataset, with query, existence and export access. |
| `AssquackResult` | Live asset, fixed publication snapshot and call-specific metadata. |
| `AssquackConfig` | Nested settings selected for execution and saved as JSON for each fresh run. |

These ten core objects and the base `AssquackError` make up the eleven prefixed
classes. Supporting records, settings, policies and specific exceptions are
unprefixed, whether exported or internal: for example `ExportRecord`,
`RetentionPolicy`, `ArtifactExpiredError` and `AssetNameConflictError`.
Queries return native DuckDB relations; there is no query wrapper.

```mermaid
flowchart LR
  Definition --> Request
  Definition --> Pipeline[Existing pipeline]
  Request --> Pipeline
  Pipeline --> Run
  Run --> Collector
  Collector --> Artifact
  Artifact --> Store
  Store --> Result
  Result --> Asset
  Result --> FixedManifest[Fixed manifest]
  Asset --> CurrentManifest[Latest manifest]
  Config --> Request
```

## Definitions and Requests

`@asset(table, ...)` returns `AssquackDefinition`. Its `.with_arguments()`,
`.with_options()` and `.cache_first()` methods return independent definitions.
They keep original templates so later overrides can replace earlier bindings.
Argument values and config objects retain ordinary Python references.

```python
@asset("{customer}.orders_{region}")
def orders(customer: str, region: str):
    return [{"customer": customer, "region": region}]

acme = orders.with_arguments(customer="acme")
# orders.table is "{customer}.orders_{region}"; acme.table is "acme.orders_{region}".
published = await acme(region="west")
rows = await published.asset.query("SELECT customer, region")
```

Declarations and derived copies neither execute nor register metadata. Calling a
definition creates a coroutine; resolution happens when it is awaited. Its
`__call__()` uses `definition.request(args, kwargs, *, config=None)` to bind defaults, select
config and return a fully resolved `AssquackRequest`. The request itself does not
execute or open the database. Its `request_id` hashes asset ID, function module/qualified name, defaulted arguments,
operation name and write mode. The asset ID hashes name and schema/table; database
path and runtime config do not affect identity. All three IDs use 32-character MD5 digests. Repeated requests can share that hash but create
separate runs. Request values are not a serialization of arbitrary Python inputs.

The definition passes its resolved request directly to the existing numbered
`run_pipeline()` function. No separate callable class is needed; progress belongs
to each run, never the shared definition.

Maitland's original vision included a separate execution callable. In this
implementation that wrapper added only request resolution and a pipeline call,
with no independent state, policy or capability. Leaving it out reduces
indirection while preserving the pipeline's coordination and the run's state.

## Incoming Data and Artifacts

`AssquackArtifact(data=...)` supplies ordinary supported data or a stream. The
collector consumes an unpersisted input artifact once and releases its `data`
reference. Such input envelopes do not become separate persisted datasets for
each yielded page. The collector returns one completed aggregate artifact for the
whole run: six input pages may become three fragment files.

```python
from assquack import AssquackArtifact

@asset("main.orders")
def orders():
    yield AssquackArtifact([{"id": 1}])
    yield [{"id": 2}]

published = await orders()
incoming = published.incoming_artifact
rows = await incoming.query("SELECT id")
```

`incoming_artifact` is this invocation's provenance, not the current asset's
manifest. On a cache hit it is an empty `AssquackArtifact(cached=True)`. Its `run_id`, `directory`, `fragments`,
`row_count`, `complete` and `staging_table` describe capture.
After capture, data is released; storage references and recorded metadata remain. Failed capture
keeps completed-file references and the owned directory, but stays incomplete;
its total count is unknown. Partial files remain in that directory as evidence.

`await artifact.query(sql=None, params=None)` reads only the retained typed
staging table, with its established schema and publication metadata columns.
It never reads raw fragments, repeats inference, substitutes the current
published table, or fabricates an empty relation. Empty inputs use their real
empty staging table. An artifact must be collected and staged before querying.

A cache-hit artifact has `cached=True` and no run ID, store, staging table or
fragments. Its `query()` returns `None` immediately, without database or file
access. `result.run_id` still identifies the reused publication. The query return
type is `duckdb.DuckDBPyRelation | None`; real artifacts continue to query only
retained staging. Supplying the cached artifact as input contributes no rows;
supplying the whole cached result reads its maintained asset.

Defaults retain one successful and three failed staging tables, zero successful
fragment sets and three failed fragment sets per destination. Holding an artifact
does not prevent cleanup. `ArtifactExpiredError` identifies the run when retention
removed its staging table, even if raw fragments remain as diagnostic evidence.
Unrelated database errors keep their own error types. Recorded run ID and row
count remain available after expiry. An artifact with retained staging can supply
another function without rerunning its source; an expired one cannot.

`AssquackCollector(store, request, run_id, artifact)` is the execution integration
interface. It creates and claims the run directory; the run must already be
registered. `await collector.collect(value)` returns the aggregate artifact.
Always call `collector.close()` in `finally` to close capture after success or
failure. Normal callers use a definition; the pipeline owns this lifetime.

## Store, Asset and Manifest

`AssquackStore(config)` attaches the configured database using the existing shared
connection and locks. `store.connection()` provides a locked operation;
`store.transaction()` belongs inside it. The pipeline retains its explicit
publication transaction around `store.publish(...)`, which replaces the table,
measures its final row count and records publication atomically. Existing schema
and publication helpers remain internal; no second storage implementation exists.
`manifest()`, `stage()` and `cleanup()` acquire the connection lock themselves.
Metadata-writing methods are execution helpers used inside `store.connection()`;
`publish()` additionally requires the explicit `store.transaction()` shown in the
pipeline.

`AssquackAsset(store, table, name)` identifies the maintained dataset. Its
registered `name` remains stable when another operation publishes. `table` is a
`TableReference`; normal execution constructs the asset. Its methods are:

- `await asset.query(sql=None, params=None)` returns a native relation over current data.
- `asset.to_df()` fetches a pandas DataFrame.
- `asset.exists()` checks table presence and successful current publication together.
- `asset.export(destination)` writes the current table and records its publishing run.
- `asset.manifest` loads the latest publication and its exports.

The store returns `None` when no publication exists; `asset.manifest` raises
`LookupError`. Manifest fields are `database_path`, `table`, `run_id`, `request_id`,
`asset_name`, `operation_name`, `last_updated_at`, `published_row_count` and
`exports`. The immutable export collection contains `ExportRecord` objects with
ID, logical/resolved URI, format, rows and time. `last_updated_at` means successful
publication, including an update that leaves rows unchanged.

A decorated call returns `AssquackResult(asset, manifest, incoming_artifact)`.
Its `cached` property reads `incoming_artifact.cached`; the flag is stored only on the artifact.
Its manifest is fixed; `result.run_id` reads that snapshot's run ID. Cache hits
reuse the published run, set `cached=True` and return an empty cached incoming
artifact, without a new persisted run. Later publications change `result.asset.manifest` but not
`result.manifest` or `result.run_id`. Access configuration via `asset.store.config`;
publication metadata belongs on the manifest, without duplicate asset shortcuts.

`asset.exists()` returns true only when its table exists and its currently
registered publishing run succeeded. It follows the live dataset, not an older
result's fixed run. A successful empty table is valid. A failed refresh can leave
the previous successful dataset available, and failed exports do not undo publication.
Returning a result from another decorated function reads `result.asset` as the
input dataset. It does not rerun the source or freeze its current rows.

Keep `name` on the decorator and add optional `operation_name`, defaulting to the
resolved asset name. Functions writing to one table must agree on its registered
name. A conflicting name raises `AssetNameConflictError` before execution;
distinguish their work with operation names instead. See the [hourly merge and nightly refresh example](developer-examples.md#operation-names-for-one-dataset) for the intended future use alongside multiple write modes.

Definition `.query()` preserves cache-aware convenience: resolve the request,
reuse a valid matching current publication or execute before querying. Asset
queries simply read the maintained table.

## Data Zones and Counts

| Zone | Data | Lifetime |
| --- | --- | --- |
| Raw | Incoming NDJSON fragments | Per-table successful/failed run retention. |
| Staging | Typed incoming table in `assquack_stage` | Per-table successful/failed run retention; independent of raw fragments. |
| Publication | Maintained destination table | Latest successful publication. |

Incoming rows are counted by the existing writer. Published rows are measured
from the final table inside the publication transaction, never copied from the
incoming count. Runs store `incoming_row_count` and `published_row_count` separately;
measurements remain NULL until known, and a completed empty dataset records zero.

Append and merge remain future work; staging retention is implemented. Their incoming
count would not describe the entire asset. This phase implements replace only.

## Metadata

`requests` stores request identities; `runs` stores attempts and saved config;
`assets` registers the derived asset ID, unique name, schema/table, config and latest publication; `exports` records published outputs.
No extra tables exist for definitions, collectors or manifests. Fragment paths use `database_id=<database-id>/asset=<safe-name>/request_id=<request-id>/run_id=<run-id>`.
Old path spellings are not supported or migrated. See the [metadata DDL](storage-model.md#metadata-ddl).

This pre-release rename requires a fresh compatible database. Older databases and
files are not migrated or deleted.

## Related Docs

- [Developer API](developer-api.md): declarations, cache policy and query syntax.
- [Lifecycle](materialization-lifecycle.md): the preserved numbered pipeline.
- [Storage](storage-model.md): metadata, locks and fragment retention.
- [Configuration](configuration.md): selected config and saved JSON snapshots.
- [Implementation phase](epics/04-asset-model/01-object-boundaries.md): approved scope and validation.
