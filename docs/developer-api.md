# Assquack Developer API

Assquack is a standalone, framework-agnostic Python package for DuckDB-native
data assets.

Package import:

```python
from assquack import asset
```

Detailed usage examples live in [developer-examples.md](developer-examples.md).
This document defines the developer-facing contract.

## Package

To inspect publication history, query `assquack_meta.requests` for
`first_materialized_at` and `last_materialized_at`. These nullable timestamps
describe successful publication, not registration or attempted execution.
Use `assquack_meta.runs` for attempts and statuses. See the
[storage contract](storage-model.md#asset-tables) for cache and failure semantics.

The target package name is `assquack`.

The core package must not depend on Prefect or any other orchestrator. Runtime
adapters can call Assquack later, but the public API should work in ordinary
Python processes, notebooks, tests, CLIs, and orchestration frameworks without
changing asset definitions.

## `@asset`

`@asset` decorates a Python function and returns an `AssquackDefinition` definition.
Calling the definition creates a coroutine; awaiting it returns an `AssquackResult`.
See [asset concepts](asset-concepts.md) for the object boundaries and naming rule.

The required table-first signature implements the 28 October 2026 clarification
and supersedes the positional-export API. See the
[decision record](journal/2026-09-08-mvp-scope.md#table-first-decorator-decision-27-october-2026).

Minimal shape:

```python
@asset("sales.orders")
async def orders():
    ...
```

The first positional argument is the DuckDB schema/table name. It can instead be
written explicitly as `table="sales.orders"`. The remaining arguments are
keyword-only, ordered `mode`, `name`, `operation_name`, `export`, then `cache_expiration` and `config`. Database-file
placement remains configuration-level. Table is required: omission raises
`TypeError`; `None`, empty, and blank table names are rejected before
materialization. Explicit table templates remain supported. Keyword arguments
may be supplied in any order.

Typed contract shape:

```python
from typing import Literal, TypedDict
from datetime import timedelta


AssetMode = Literal["replace"]
ExportFormat = Literal["parquet", "json", "csv"]


class ExportSpec(TypedDict):
    uri: str
    format: ExportFormat

asset(
    table: str,
    *,
    mode: AssetMode = "replace",
    name: str | None = None,
    operation_name: str | None = None,
    export: str | ExportSpec | None = None,
    cache_expiration: timedelta | None = None,
    config: AssquackConfig | None = None,
)
```

The implementation may add narrowly scoped options over time, but database
placement must remain configuration-level rather than a decorator argument.

### Multiple assets writing to the same table

Several functions may update the same dataset, but must declare the same asset
`name`. Give them different `operation_name` values when their work needs to be
distinguished. A conflicting asset name raises `AssetNameConflictError` before
function execution; the error identifies the registered name and suggests using
`operation_name`.

With replace mode, the last successful publication replaces the whole table.
Arguments and operation names do not create separate copies. For concurrent
calls, starting first does not guarantee publishing first. Database writes are
serialized within one process; separate writer processes are unsupported.
See [concurrency](storage-model.md#concurrency).

Retention is shared across requests writing to that database, schema and table.
Defaults retain one successful staging table, three failed staging tables,
zero successful fragment sets and three failed fragment sets. Use different
destination tables when outputs must remain independently available.

Request identity includes the resolved database path, schema/table, asset name,
operation name, function module/qualified name, defaulted arguments and write
mode. Retention, memory limits, TTL and export placement are excluded. Separate
config objects pointing to the same destination do not inherently create different
identities. Run identity combines request identity with its start timestamp.

## Export Aliases

Export declarations use the keyword-only `export=` argument, after `name`.
For example:

```python
@asset("sales.orders", export="sales/orders.parquet")
@asset(table="sales.orders", export="sales/orders.parquet")
```

These two declarations are equivalent. With `export` omitted, the asset has no
automatic export declaration. Relative export paths retain `assquack://` alias
resolution; that behavior does not make them positional decorator arguments.

## File Type Aliases

An export target can be either a path or a file type alias.

- `export="parquet"` means export the asset as Parquet under the configured
  default export base, deriving the concrete path from the asset name.
- `export="json"` and `export="csv"` are file type aliases with the same
  default-path behavior.
- A path suffix such as `.parquet`, `.json`, or `.csv` selects that export
  format from the explicit path.
- A compound alias such as `bronze/orders.parquet|json` requests an additional
  legacy-compatible export format while keeping the explicit path as the primary
  target.

Export aliases affect compatibility artifacts only. The canonical materialized
state is the DuckDB table managed by Assquack.

Export aliases do not determine the asset name, and the resolved export
destination is not part of the canonical identity. Changing an
export base URI or moving from local exports to ADLS should not invalidate the
DuckDB asset table.

## ExportSpec

`ExportSpec` is the structured form of an export target. It should stay small in
the bootstrap API:

- `uri`: the explicit export URI or configured-alias path to write.
- `format`: one of `"parquet"`, `"json"`, or `"csv"`.

The MVP can model this as a `TypedDict`, frozen dataclass, or Pydantic model,
but the public type should remain concrete enough for autocomplete and static
checking. Avoid accepting arbitrary dictionaries for export configuration at the
asset decorator boundary.

## Optional Overrides

A table must be supplied. Asset names default to the resolved table template
(for example, `sales.orders`), and
materialization mode defaults to `replace`. Developers can set:

- `name=` is the stable logical asset name used in manifests, metadata, and
  derived default export paths.
- `operation_name=` optionally names this update operation; it defaults to the resolved asset name.
- `table=` is the stable DuckDB schema/table target exposed for querying.
- `mode=` selects the materialization strategy. The default is `replace`.

The MVP mode is `replace`: build staging tables for the run, then
transactionally replace the current table. Planned follow-up modes include
`append`, `merge`, and `snapshot`.

Because public contracts should be autocomplete-friendly, `mode` should be typed
as a narrow literal or enum rather than accepted as an arbitrary string. The MVP
contract is intentionally small: only `"replace"` is valid.

The declared mode is carried into execution and stored as
`assquack_meta.requests.materialization_mode`. Unsupported modes are rejected
before extraction or database writes. Commit strategies are framework-owned;
there is no public strategy registration or injection API.

There is no `database=`, `database_path=`, `artifacts_dir=`, or equivalent
per-asset database placement argument. Database path, locking, DuckDB options,
and export base URI belong to Assquack configuration and deployment.

## Calling Assets

Await a decorated call: `result = await orders()`. Its `AssquackResult` contains:

- `asset`: current maintained dataset, with `query()`, `to_df()`, `exists()` and `export()`.
- `manifest`: fixed publication metadata snapshot for this call.
- `run_id`: property returning that fixed manifest's run ID.
- `incoming_artifact`: always an `AssquackArtifact`; this execution's input, or
  an empty artifact with `cached=True` on a cache hit.
- `cached`: whether the call reused a valid publication.

`result.asset.manifest` loads the latest publication. A later update changes
that live lookup, while `result.manifest` and `result.run_id` remain fixed.
The snapshot does not freeze the dataset's rows. Use `result.asset.store.config`
for configuration and `result.asset.name` for the registered dataset name.

`result.asset.exists()` internally checks both physical table presence and whether
the current registered publishing run succeeded. It follows the live dataset, not
the result's fixed run ID. Successful empty tables are valid. A failed update can
leave the previous successful dataset available; failed exports do not undo
publication. There is no separate public publication-success method.

## Querying

`await orders.query(...)` resolves the definition and uses a matching current
publication under its cache policy, refreshing missing or expired data before
querying. Bind function arguments with `.with_arguments(...)` first. Without a
TTL, this convenience permits unlimited reuse; zero TTL forces refresh.

`await result.asset.query(...)` and `duckdb.query(...)` read existing data without
running the function. Definitions do not provide an `exists()` method.

```python
relation = await orders.query("SELECT count(*)")
result = await orders()
current_rows = await result.asset.query()
original_run = result.run_id
latest_run = result.asset.manifest.run_id
```

Incoming artifacts expose fixed `run_id` and `row_count` metadata. Their queries
read only their retained typed staging table. Staging removed by retention raises
`ArtifactExpiredError`, even if diagnostic fragments remain. There is no fragment
fallback or repeated inference. Empty inputs query their real empty staging table;
unstaged artifacts must be staged first. Holding the object does not extend its lifetime.

A cache-hit artifact has `cached=True` and no run ID, store, staging table or
fragments. Its `query()` returns `None` immediately, without database or file
access. `result.run_id` still identifies the reused publication. The query return
type is `duckdb.DuckDBPyRelation | None`; real artifacts continue to query only
retained staging. Supplying the cached artifact as input contributes no rows;
supplying the whole cached result reads its maintained asset.

### FROM-first result queries

The 5 November 2026 decision replaces the original MVP's `FROM data` contract.
Callers omit the source `FROM` clause:

```python
published = await orders()
await published.asset.query("SELECT count(*)")
```

Assquack supplies `FROM "database"."schema"."table"` using the result's known
physical table, then appends the caller's SQL unchanged. With no SQL argument,
it returns a relation over that table. `params` passes to native DuckDB binding;
values are never interpolated into SQL.

This deliberately departs from Maitland's original MVP alias design. A shared
`data` name can collide with existing tables or Python variables, allowing native
name precedence to select an unintended source. Supplying the fully qualified
source directly avoids that ambiguity for the asset/result query without an
alias, registration, collision guard or SQL parsing/rewriting layer.

The supplied SQL is a continuation of DuckDB's FROM-first syntax, for example
`SELECT ... WHERE ... GROUP BY ... ORDER BY ...`. For a complete query beginning
with `WITH`, save the returned relation in a Python variable and compose it using
native DuckDB. See [both query avenues](developer-examples.md#composing-queries).

Executing a definition and querying its returned asset are separate operations. The returned
SELECT relation is lazy; composing another query does not require fetching its
rows first. Fetching or displaying results triggers execution.

See the [decision and implementation status](epics/01-mvp/07-default-connection.md#from-first-decision-5-november-2026).

## General database queries

Use synchronous `duckdb.query(sql, params=...)` for general SQL. It and
`await definition.query(...)` / `await result.asset.query(...)` return native
`duckdb.DuckDBPyRelation` objects on the default connection. There is no public
`assquack.query` or `assquack.use_config` API.

Assquack does not parse, qualify, normalize or rebuild developer SQL. DuckDB owns
name resolution, including CTEs, Python replacement scans, table functions,
macros and table-name strings or parameters. Its default database and search path
apply with one or several attachments; use explicit catalog names when useful.
Functions invoked by application SQL can have side effects. Malformed or
unsupported statements receive native DuckDB errors.

### Database initialization

Set `ASSQUACK_HOME` or `ASSQUACK_DATABASE_PATH` before `import assquack` to open or
create that database, bootstrap metadata and select it as DuckDB's default at
import. Resource-only settings do not trigger creation. Without placement settings,
import creates no Assquack disk database. See
[configuration](configuration.md#core-paths) for the exact trigger.

Alternatively, initialize a Python config explicitly:

```python
people = AssquackConfig(home=Path("./people"), attachment_name="people")
people.attach()
rows = duckdb.query("SELECT * FROM hr.employees WHERE id = ?", params=[42])
```

Configs and decorators remain lazy. The first Assquack attachment selects the
default; later attachments leave it unchanged. Native `USE` and `SET search_path`
choices remain in effect across subsequent Assquack calls. Asset configuration
selects its write destination, independently of general SQL name resolution.
Different files need distinct attachment names; name/path conflicts fail clearly.

### Chaining queries by Python variable name

```python
import duckdb

employee_data = await employee_asset()
department_data = await department_asset()
employees = await employee_data.asset.query()
departments = await department_data.asset.query()
joined = duckdb.query(
    "SELECT e.id, d.name FROM employees e "
    "JOIN departments d ON e.department_id = d.id"
)
summary = duckdb.query("SELECT count(*) FROM joined")
```

The assets may publish to different registered databases. Use native methods such
as `.filter()`, `.project()`, `.fetchall()` and `.df()` directly. Native
`relation.query(alias, sql)` keeps DuckDB's own signature; there is no result
wrapper or `.relation` property. The initial asset query uses its fully qualified
physical source, with no `data` alias. In subsequent native SQL, DuckDB's normal
CTE/table precedence over Python variables still applies; use distinct names.
Assquack does not convert results or modify caller locals. Referencing variables
only inside SQL can trigger unused-variable lint warnings; calling the relation's
`.query(alias, sql)` references it in Python but requires an explicit alias.
The [examples](developer-examples.md#composing-queries) show both choices. Neither
requires an Assquack-specific wrapper or mandatory lint configuration.

### Results and lifetime

DuckDB query relations are lazy, not frozen snapshots. After a table replacement a retained
relation can read new rows or fail if its bound schema is no longer compatible.
No root query refresh or explicit cleanup is required. Results remain usable
after subsequent queries and asset executions.

Assquack retains attachments for the process lifetime and never closes the default
connection after an operation. Do not close, replace, detach, or manually manage
transactions on that connection while Assquack uses it. Its file handles can
prevent another process or an independently opened connection from accessing the
same files, particularly on Windows. Independent connections remain useful for
other databases, but their relations cannot be captured or joined on this engine.
Foreign relation capture raises a clear error; there is no silent transport copy.

Database operations run synchronously on the calling thread. Assquack coordinates
its own complete publication transactions, with no transaction or lock across
awaited source execution. Arbitrary multi-threaded calls directly to DuckDB's
global connection bypass that coordination and are unsupported. See
[storage concurrency](storage-model.md#concurrency) and
[direct capture](materialization-lifecycle.md#fragment-capture).

Table globbing remains deferred. No separate cross-database query API is needed:
use qualified catalogs or native relations on the shared connection.

## Cache First

Set `@asset("sales.orders", cache_expiration=timedelta(hours=2))` to reuse a
valid materialization on ordinary calls until two hours after publication (the
exact TTL boundary is expired). Omitted
or `None` expiration leaves normal calls uncached; zero also disables reuse.
Negative durations raise `ValueError` at declaration. Bound assets retain this
default.

`.cache_first()` returns an asset callable that prefers the latest valid cached
materialization. If metadata says the cache is valid and the current table still
exists, the callable returns an `AssquackResult` with `cached=True` without rematerializing the
wrapped function.

Fluent overrides return a new definition without changing the decorated asset:
`.cache_first(timedelta(minutes=10))` overrides its TTL, `.cache_first()` (or
explicit `None`) allows unlimited reuse, and `.cache_first(timedelta(0))` forces
a refresh. Cache policy is not part of request identity, so these views share the
same materialization.

Cache state is based on Assquack metadata tables and the DuckDB current table,
not only on whether an exported file exists.

## Bound Arguments

`.with_arguments(**kwargs)` returns an argument-bound asset callable. Bound
arguments participate in:

- calling the wrapped Python function;
- resolving templated export aliases, names, and table conventions;
- deriving the stable request identity for metadata and cache lookup.

Bound arguments preserve legacy path-template ergonomics without making the API
depend on a particular orchestration framework.

## Call arguments and execution

Calling an asset returns a coroutine. When execution starts, Assquack binds supplied
and default arguments, selects the effective configuration, and creates a fully resolved
`AssquackRequest`, including identity, table and export declarations. The resolve
stage then registers that identity and checks the cache before calling the producer. Missing or invalid function arguments are reported when the
call is awaited, because argument binding happens then.

Argument values retain ordinary Python references. Changes to a list or dictionary
before awaiting are visible to the producer and identity calculation. If the producer
then mutates that value, the caller sees the mutation too; the already resolved
identity and paths do not change. Mutable defaults behave like ordinary Python defaults.
There are no recursive argument copies. All registered calls save a JSON configuration
snapshot for diagnostics and later cleanup; execution still uses the selected object.

Derived assets still keep independent options and original templates: formatting
one derivative cannot overwrite a sibling's export declaration. Configuration is
shared, so change it before execution or between calls, not during an active call.
Export resolution still captures its own write paths and credentials for the operation.
Arbitrary arguments are not persisted. Ordinary configuration fields are saved
in `runs.config`, with local storage paths resolved to absolute paths.

An `AssquackRun` tracks all six stage outcomes, including cleanup, independently of the request.
See [lifecycle](materialization-lifecycle.md#lifecycle-at-a-glance).

## Accepted Inputs

Asset functions may return or yield batches. Supported inputs are:

- Python mappings and lists of mappings;
- sync and async iterables;
- pandas DataFrames;
- Arrow Tables and RecordBatches;
- DuckDB relations owned by the default connection;
- `AssquackResult` values (read through `.asset`), `AssquackAsset` table references, `AssquackDefinition` definitions and
  `AssquackArtifact` inputs (raw inputs are consumed; completed artifacts are read).

Asset authors must decode HTTP responses before returning their JSON data.
Results and assets read the maintained table directly; definitions execute with their normal
cache preference and the calling asset's configuration. Mixed sync/async yields
are supported, and empty inputs produce no fragments.

Assquack treats these values as observed data for the current run. The
materializer normalizes them into local NDJSON fragments, uses DuckDB's native
JSON reader to infer the current run schema, and updates the current table
according to the asset's mode.

## Related Docs

- [Developer Examples](developer-examples.md): short usage examples for this
  API contract.
- [Materialization Lifecycle](materialization-lifecycle.md): what happens when
  an asset is called.
- [Exports](exports.md): how keyword export paths and file type aliases become
  compatibility artifacts.
- [Configuration](configuration.md): where database paths and export bases are
  configured.
- [Storage Model](storage-model.md): the tables and locks behind asset results.

## Asset config and option copies

Assets accept a default
`AssquackConfig` through `@asset(..., config=...)`, avoiding repeated config
arguments at every execution call.

`with_options()` accepts the same settings as the decorator: `table`,
`mode`, `name`, `operation_name`, `export`, `cache_expiration`, and `config`. It returns a new asset,
preserving its function, bound arguments, and unspecified settings. The original
asset remains unchanged. Neither configuration nor binding executes the asset.
A separate `with_config()` convenience method is not part of this goal.

The distinction is what each setting controls:

| Category | Settings |
| --- | --- |
| Execution config | Home, database path, DuckDB resources, fragment settings, export destination |
| Asset options | Table, mode, name, operation name, cache expiration, export path/format, attached config |
| Function arguments | Inputs to the wrapped function, bound through `with_arguments()` |

Config supplies export destination bases; the asset's export option supplies its
output path/format. Environment variables are a configuration source, not the
boundary between config and asset options.

Attach a config once, then copy settings independently:

```python
@asset(
    table="bronze.{endpoint}",
    export="bronze/{endpoint}.parquet",
    cache_expiration=timedelta(hours=2),
    config=local_config,
)
async def api_asset(endpoint: str):
    return paginate_api(endpoint)

profiles = api_asset.with_arguments(endpoint="profiles")
prod_profiles = profiles.with_options(config=prod_config)
uncached_profiles = profiles.with_options(cache_expiration=None)

await profiles()
await prod_profiles()
```

An explicit execution-time config takes precedence over the asset's attached
config. Without either, ordinary `AssquackConfig` defaults apply. This is config
selection, not a merge of two config objects. Omitted options retain their values;
explicit `None` clears nullable options such as export, cache expiration or
attached config. Required options remain validated as in the decorator.

This follows MAD.Prefect's copy-and-customise behaviour without adding a Prefect
dependency. See [configuration](configuration.md) for the config model and
[implementation tracking](epics/01-mvp/03-query-and-cache.md#asset-options-and-attached-config)
for acceptance criteria.

Definition execution uses this config selection. Returned assets use their store
for queries, existence checks and exports.
Passing `assquack_config=None` means no call override. `with_options(name=None)`
restores the table-derived default. Changing `table` updates a default-derived
name and preserves an explicit `name`. Names retain their original templates:
`@asset("bronze.{endpoint}")` bound with `endpoint="profiles"` has the name
`bronze.profiles`; rebinding or passing execution arguments resolves the name
from the same table template. An explicit cache expiration reset disables
cache reuse, including on a `cache_first()` copy; omitting it retains the fluent
cache policy.

Returned or yielded asset definitions execute with the parent materialization
config as an explicit override. Direct Python calls to another asset select their
own explicit or attached config; there is no ambient config propagation. Attach
the shared config to each directly called dependency.
