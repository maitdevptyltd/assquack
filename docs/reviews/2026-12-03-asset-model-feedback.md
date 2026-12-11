# Asset model branch feedback

Branch: `refactor/asset-model`
Parent: `feat/table-fragment-retention`
Last updated: 2026-12-07

Upon review, we discussed seven changes compared with the parent branch.
The seventh describes the metadata schema supporting the functional changes,
rather than an additional independent functional change. This document records
each change and the feedback provided by the author. All seven have been
discussed. Feedback describes requested behaviour, not a claim that the current
implementation satisfies it.

Field and method changes below are explicit API proposals. Names already agreed
in discussion are identified as such; newly specified spellings are labelled
as proposed rather than attributed to the author as exact wording.

Implementation update: the next pass implements these review decisions. See the
[asset-model epic](../epics/04-asset-model/01-object-boundaries.md) for the final
contract, completed checklist and validation. The descriptions below preserve
the reviewed baseline and feedback.

## Change 1: Querying no longer implicitly runs the producer

The parent exposed `.query()` on the callable definition, which could run the
producer before reading. The proposed model removes that entry point: callers
explicitly run the definition, then query the returned asset's published table.

### Feedback provided by the author

This departs from the intended goals. Retain cache-aware `.query()`.

The `.query()` entry point must capture the resolved identity, check for an
available publication matching that identity, and use it when its cache is valid.
If the publication is missing or out of date under the applicable cache policy,
it must repopulate the data before executing the query.

This is MAD.Prefect functionality that must be retained through the asset model
refactor. Separating definitions from published assets must preserve this
convenience. The exact placement of this entry point within the new object model
remains to be settled; the required cache-aware behaviour is confirmed.

Status: **Implemented in the next pass.**

## Change 2: Returned objects report the latest publication's metadata

Previously, the returned Python object retained its original run ID and row
count, even though queries read the current table. In the proposed model,
`run_id` and `published_row_count` look up the latest publication's metadata.
After another run updates the same table, both objects report that newer
publication's run ID and row count.

### Feedback provided by the author

Distinguish the particular run's incoming artifact from the maintained asset:

- **Artifact row count and artifact run ID:** describe what that particular run
  supplied and remain fixed.
- **Asset row count and asset latest run ID:** describe the maintained dataset's
  total size and latest update, and follow subsequent publications.

The maintained asset's row count changing is correct. The original run's
identity must remain available and must not silently change. The requested
distinction is explicit; it is not an unresolved design decision.

With the subsequently agreed, deduplicated structure in point 8, use the
following attribute mapping. Current dataset metadata is accessed through the
asset's manifest, not duplicate asset shortcuts:

| Current attribute | Requested/proposed attribute | Behaviour |
| --- | --- | --- |
| `AssquackArtifact.incoming_row_count` | `result.incoming_artifact.row_count` | Rename to `row_count`; fixed count of this run's incoming rows. |
| `AssquackArtifact.run_id` | `result.incoming_artifact.run_id` | Keep `run_id`; fixed identity of the artifact's run. |
| `AssquackAsset.published_row_count` | `result.asset.manifest.published_row_count` | Remove the asset shortcut; read the latest publication's total rows from its manifest. |
| `AssquackAsset.run_id` | `result.asset.manifest.run_id` | Remove the asset shortcut; read the latest publishing run from its manifest. |
| No fixed run ID on the current returned asset | `result.run_id` | Property returning the fixed `result.manifest.run_id`, including the reused publication on a cache hit. |

These attribute renames do not rename the separately accepted database columns
`incoming_row_count` and `published_row_count`. The manifest's `run_id` and
`published_row_count` continue to describe its particular publication snapshot.

Future merge behaviour illustrates the distinction: incoming rows may update
existing records, so the artifact's row count is not the asset's total row count.
Merge and append are not implemented yet.

Status: **Implemented in the next pass.**

## Change 3: Incoming data can be queried separately from the asset

The returned asset now exposes `incoming_artifact`, allowing queries against the
particular run's incoming data separately from the maintained dataset. Currently,
these queries read raw fragments, staging tables are removed during cleanup,
and a cache hit has no incoming artifact. Fragment retention can therefore remove
the data needed by an existing artifact object.

### Feedback provided by the author

Introduce a dedicated `RetentionPolicy` object under `AssquackConfig`, with
independently configurable staging-table and fragment retention. Use these
defaults, expressed as numbers of runs retained:

| Data retained | Successful runs | Failed runs |
| --- | ---: | ---: |
| Staging tables | 1 | 3 |
| Fragments | 0 | 3 |

Failed staging tables can only be retained if the run reached the point of
creating them. Preserve the parent's destination-table scope for retention.

Artifact queries must read only retained typed staging tables, so the latest
successful input remains queryable after its raw fragments are removed. This is
an explicit requirement: no fallback to raw fragments and no repeated inference.
When staging expires, raise `ArtifactExpiredError` even if diagnostic fragments
remain. Empty inputs query their actual empty staging table; do not fabricate an
empty relation after cleanup.
Older incoming data may expire as subsequent runs complete; the original
artifact run ID and recorded row count must remain available after cleanup.

Add a dedicated `ArtifactExpiredError` when an artifact query cannot proceed
because retention removed its staging table. Identify the run and explain that
its data expired under the retention policy. Do not use this error for unrelated
failures such as database access errors.

The intent is to avoid retaining successful raw fragments alongside staging
data while preserving recent inputs for inspection. Storage savings and query
speed improvements have not been benchmarked.

The dedicated `RetentionPolicy` type and four defaults are agreed. Explicit
configuration proposal (field spellings proposed during the discussion):

```python
AssquackConfig(
    retention=RetentionPolicy(
        successful_staging_runs=1,
        failed_staging_runs=3,
        successful_fragment_runs=0,
        failed_fragment_runs=3,
    ),
)
```

`AssquackConfig.retention` is a proposed new configuration attribute. Move the
existing `ingestion.fragment_successful_runs_retained` setting to
`retention.successful_fragment_runs`, and `ingestion.fragment_failed_runs_retained`
to `retention.failed_fragment_runs`. The two staging settings are new.
`ArtifactExpiredError` is the agreed new exception name.

Status: **Implemented in the next pass.**

## Change 4: `.exists()` checks table presence only

Before the first refactor, `.exists()` checked that the current publication matched
the requested identity. In the committed first refactor (`264b24f`), the asset
method checked only whether the table existed. This was the reviewed baseline,
not the final requested behaviour below. This public convenience method was called by
tests, not the processing pipeline. Separate cache validation still checks
publication identity and expiry.

### Feedback provided by the author

Make `.exists()` perform two internal checks:

1. Does the maintained dataset's table exist?
2. Did its current registered publishing run succeed?

Both must pass. This is one public method, `result.asset.exists()`, for replace
and future merge behaviour. A successful empty table is valid; this does not add
a row-count requirement. A failed update can leave the previous successful
dataset available. Publication success is distinct from export success.

The earlier proposal for `result.published_successfully()` was an agent
misinterpretation of the requested two-step check, not an additional requirement.
Remove that method. The asset follows the live dataset and checks its current
publication; `result.manifest` and `result.run_id` remain fixed metadata snapshots.
Detecting manual alterations to the table is outside this requirement.

Status: **Implemented in the next pass.**

## Change 5: Publication counts the finished table's rows

Previously, the published row count reused the incoming row count. Publication
now executes `SELECT count(*)` against the finished table inside the publication
transaction. This distinguishes the dataset's total size from the number of
incoming rows, which will matter for future merge and append behaviour. The
additional query's performance impact has not been measured.

### Feedback provided by the author

No feedback. This is a valid change and is accepted as proposed.

Status: **Reviewed; no changes requested.**

## Change 6: The manifest exposes publication metadata and export records

The asset's `.manifest` groups the current publication's database and table
reference, run and request identities, definition name, publication timestamp,
published row count, and export-record objects. Export records describe files;
they do not contain the exported data. Only exports for the current publication
are included.

### Feedback provided by the author

Rename `materialized_at` to `last_updated_at` to describe the maintained dataset
consistently across replace and future merge and append operations. It means
the last successful publication, including one that produces no data changes;
failed attempts do not advance it. No other changes requested for this item.

Explicit agreed attribute rename:
`AssquackManifest.materialized_at` -> `AssquackManifest.last_updated_at`.
This applies to both `result.manifest.last_updated_at` and
`result.asset.manifest.last_updated_at`. Renaming database timestamp columns
was not requested in this item.

Status: **Implemented in the next pass.**

## Change 7: Metadata tables distinguish requests from published assets

The first refactor, committed as `264b24f`, made these metadata changes relative
to `feat/table-fragment-retention`. This table records that baseline, not the
final requested naming:

| Parent table | Proposed table | Column changes |
| --- | --- | --- |
| `assets` | `requests` | `asset_id` becomes `request_id`; `asset_name` becomes `definition_name`; `asset_signature` becomes `definition_signature`. |
| `current_publications` | `assets` | No column changes: `schema_name`, `table_name`, and `run_id`. One record per table in a schema, identifying its latest publishing run. |
| `runs` | `runs` | `asset_id` becomes `request_id`; `row_count` is replaced by `incoming_row_count` and `published_row_count`. |
| `exports` | `exports` | `asset_id` becomes `request_id`. |

All tables are under `assquack_meta`; other columns were unchanged. These
changes support the distinction between resolved requests and maintained
datasets discussed above.

### Feedback provided by the author

The initial table split was accepted. The subsequent naming discussion revises
the requested columns on top of `264b24f`:

| Table | Required changes from the committed baseline |
| --- | --- |
| `assets` | Add `asset_name VARCHAR`: the stable name registered for the dataset. Keep `schema_name`, `table_name`, and current publishing `run_id`. |
| `requests` | Rename `definition_name` to `asset_name`; add `operation_name VARCHAR`. Store both resolved names, not just the operation name. Keep `request_id`, destination fields, materialization mode and `definition_signature`. |
| `runs` | Add `asset_name VARCHAR` and `operation_name VARCHAR`, recording both resolved names for this execution. Keep `request_id`, destination fields, separate incoming/published counts and existing diagnostics. |
| `exports` | No additional naming columns requested; retain its run and request associations. |

Resolved names are required on new asset, request and run records. Keep the
asset name named `asset_name`; do not replace it with `definition_name`.
`operation_name` defaults to the asset name but may differ when explicitly set.
Two assets can both have an operation named `deltas`; the operation name alone
never identifies their requests or runs. Point 9 specifies identity inputs.

Status: **Implemented in the next pass.**

## Point 8: Conceptual feedback on the result and object layouts

This is additional feedback on the object model, not an eighth functional
change. It clarifies how the distinctions in points 2 and 3 should be exposed.

### Feedback provided by the author

Restore `AssquackResult` as the object returned when a decorated definition is
called. Separate the maintained dataset, publication metadata, and information
about the particular call:

#### `AssquackResult`

| Attribute | Type hint | Meaning |
| --- | --- | --- |
| `asset` | `AssquackAsset` | Maintained dataset; queries read its current data. |
| `manifest` | `AssquackManifest` | Fixed publication metadata snapshot captured for this result. |
| `incoming_artifact` | `AssquackArtifact` | This execution's incoming data, or an empty artifact with `cached=True` on a cache hit. |
| `run_id` | `str` | Property returning `manifest.run_id`; not separately stored. On a cache hit, identifies the reused publication's run. |
| `cached` | `bool` | Property reading `incoming_artifact.cached`; not separately stored. |

#### `AssquackAsset`

| Attribute | Type hint | Meaning |
| --- | --- | --- |
| `store` | `AssquackStore` | Database access and configuration. |
| `table` | `TableReference` | Published table to query. |
| `name` | `str` | Stable registered dataset name; added by point 9. |
| `manifest` | `AssquackManifest` | Property fetching the latest publication metadata. |

Keep the methods `query()`, `to_df()`, `exists()`, and `export()`.
Remove the duplicate properties `request_id`, `definition_name`, `run_id`, and
`published_row_count`. Access publication metadata through `asset.manifest`,
using its separate `asset_name` and `operation_name` fields instead of
`definition_name`. Remove the `config`
shortcut; use `asset.store.config`. Do not add the previously suggested
`asset.row_count` or `asset.latest_run_id` shortcuts.

Keep `table` on both the asset and manifest: the asset needs it to query the
dataset, and a saved manifest needs it to identify the dataset it describes.

#### `AssquackArtifact`

| Attribute | Type hint | Meaning |
| --- | --- | --- |
| `run_id` | `str \| None` | Fixed run identity once assigned. |
| `row_count` | `int \| None` | Incoming row count; unknown until collection completes. Renamed from `incoming_row_count`. |
| `complete` | `bool` | Whether collection completed. |
| `cached` | `bool` | Defaults to `False`; `True` marks an empty cache-hit artifact. |
| `store` | `AssquackStore \| None` | Database access once associated with a store. |
| `staging_table` | `TableReference \| None` | That run's staging table reference, when available. |
| `fragments` | `list[FragmentFile]` | References to that run's raw fragment files. |

Optional fields allow an artifact to exist before collection. Its `query()`
method reads only its retained typed staging table and raises `ArtifactExpiredError`
when retention has removed that table, even if raw fragments remain. It never
reads fragments or repeats inference. Recorded metadata remains available.
This is the agreed public-facing layout; collection bookkeeping fields are
not enumerated here and their removal is not implied.

A cache-hit artifact has `cached=True` and no run ID, store, staging table or
fragments. Its `query()` returns `None` immediately, without database or file
access. `result.run_id` still identifies the reused publication. The query return
type is `duckdb.DuckDBPyRelation | None`; real artifacts continue to query only
retained staging. Supplying the cached artifact as input contributes no rows;
supplying the whole cached result reads its maintained asset.

#### `AssquackManifest`

| Attribute | Type hint | Meaning |
| --- | --- | --- |
| `database_path` | `Path` | DuckDB file location. |
| `table` | `TableReference` | Dataset described by this snapshot. |
| `run_id` | `str` | Publishing run's identity. |
| `request_id` | `str` | Resolved request identity. |
| `asset_name` | `str` | Registered dataset name; replaces the dataset-name role of `definition_name` under point 9. |
| `operation_name` | `str` | Name of the operation that made this publication; added by point 9. |
| `last_updated_at` | `datetime` | Successful publication timestamp; renamed from `materialized_at`. |
| `published_row_count` | `int` | Total dataset rows at publication. |
| `exports` | `tuple[ExportRecord, ...]` | Immutable collection of export-record objects; class renamed under the prefix rule below. |

`Path` is from `pathlib`; `datetime` is from `datetime`.

Explicit structural changes: change the decorated call's return type from
`AssquackAsset` to `AssquackResult`; add `asset` and the fixed `manifest` snapshot
to that result; move `incoming_artifact` and `cached` from `AssquackAsset` to
`AssquackResult`; add the result's fixed `run_id` property backed by its manifest.
Keep the live publication
lookup at `AssquackAsset.manifest`. Point 2 specifies the asset and artifact
attribute renames.

Keep call-specific information outside the manifest at the result's root.
Later updates to the dataset must not change `result.run_id` or
`result.manifest`. The current publication's metadata remains available through
`result.asset.manifest`.

This makes the distinction explicit: `result.asset` follows the maintained
dataset, while the result's manifest and run identity describe the publication
returned by that particular call. A fixed metadata snapshot does not freeze
the dataset's contents or prevent incoming data from expiring under retention.

Status: **Implemented in the next pass.**

## Point 9: Stable asset names and optional operation names

### Feedback provided by the author

Keep a name associated with the maintained dataset. A definition declares the
name of the asset it updates, following the MAD.Prefect convention. Different
functions may update the same destination table, but must agree on its asset
name. The asset's name must not change to whichever operation last wrote it.

Add the optional decorator argument `operation_name: str | None = None`.
When omitted or `None`, its resolved value defaults to the resolved asset name.
An explicitly specified operation name distinguishes work such as a daily update
from other operations contributing to the same dataset.

| API or metadata field | Change | Meaning/default |
| --- | --- | --- |
| Decorator `name: str \| None = None` | Keep the existing argument name; the `@asset` decorator makes its meaning clear. | Optional; defaults to the resolved table name. |
| Decorator `operation_name: str \| None = None` | Add this optional argument. | Defaults to the resolved asset name unless explicitly specified. |
| `AssquackAsset.name: str` | Add attribute. | Stable registered name for the dataset, accessible in templates such as `{result.asset.name}`. |
| `AssquackManifest.asset_name: str` | Replace the dataset-name role of `definition_name`. | Dataset name recorded with the publication. |
| `AssquackManifest.operation_name: str` | Add attribute. | Resolved operation name for that publication. |
| `AssquackRequest.asset_name: str` | Rename `definition_name`; persist as `requests.asset_name`. | Resolved dataset name; retained independently of operation name. |
| `AssquackRequest.operation_name: str` | Add resolved field; persist as `requests.operation_name`. | Resolved operation name, including the asset-name default. |
| Run metadata `asset_name`, `operation_name` | Record both resolved names for each fresh run. | Preserves the dataset and operation names used for that execution. |

Persist the stable asset name with the dataset registration, and preserve the
asset/operation distinction through request resolution and publication metadata.
These naming requirements supersede the earlier single `definition_name`
description. Point 7 lists the corresponding metadata column changes.

#### Request and run identity

The committed baseline calculates request identity from the function's module
and qualified name, the resolved name, and bound arguments, using SHA-256 over
sorted JSON. It calculates run identity using MD5 over the request ID and run
start timestamp. Database, schema/table and write mode are not independently
included in the baseline request hash; a default name indirectly includes the
table name.

Preserve the existing function and argument inputs, retain the asset-name role,
and extend request identity with the agreed destination, operation and mode
inputs. The requested logical inputs are:

```text
request_id = SHA256(stable serialization of {
    destination_database,
    schema_name,
    table_name,
    asset_name,
    operation_name,
    function_module_and_qualified_name,
    bound_arguments,
    materialization_mode
})

run_id = MD5(request_id + ":" + run_start_timestamp.isoformat())
```

Resolve names, destination and arguments before hashing. Omitted operation names
and explicitly supplied operation names equal to the resolved asset name must
have the same identity inputs. Bound arguments include applied defaults, as in
the existing execution path.

The asset destination is database, schema and table. Multiple `AssquackConfig`
instances are supported: different destination databases represent different
datasets, while separate config objects resolving to the same destination do
not create different identities merely because they are separate objects.
For the local DuckDB implementation, use a consistently resolved database path
and resolved schema/table names, not the Python config object's identity or a
connection's attachment alias.

Keep the entire configuration out of the hash. Retention settings, memory limits,
cache TTL and export placement do not define a different data-production request.
Write mode does: replace, append and merge must not share a request identity
merely because their function, destination and arguments match.

The run ID inherits all these distinctions through `request_id`; there is no
need to hash both names a second time. Every fresh run records both names
explicitly in its metadata as well. A cache hit reuses the published run ID in
`result.run_id` and creates no additional persisted run record.

Nested-definition serialization stability, code-change cache invalidation and
identical-timestamp run collisions are [deferred potential defects](../potential-defects/README.md),
not additional implementation requirements for this refactor. Keep the existing
timestamp-based run-ID calculation while extending its request-ID input.

Raise `AssetNameConflictError` before executing the function if the destination
table is already registered under a different asset name. Different operation
names for the same registered asset are allowed. The error should identify the
table, registered name and conflicting name, and suggest using `operation_name`
to distinguish the work instead of changing the asset's name.

#### Agreed naming: keep `name` in the decorator

Keep `name` rather than renaming it to `asset_name`. The `@asset` decorator
already establishes what is being named. Add `operation_name` alongside it:

```python
@asset(
    "sales.orders",
    name="orders",
    operation_name="daily_orders",
)
```

The conflict error should use the same argument names:

```text
Table 'sales.orders' is registered as asset 'orders',
but this definition specifies 'daily_orders'.
To name a different operation on this dataset, use
name='orders', operation_name='daily_orders'.
```

Keep `name` on `.with_options()` and the definition's declaration fields too;
add optional `operation_name` consistently to those interfaces. The dataset
object exposes `asset.name`. Requests, runs and manifests use the explicit
fields `asset_name` and `operation_name`, where both meanings must be clear.
The earlier decorator rename proposal is withdrawn.

Status: **Implemented in the next pass.**

## Additional naming feedback: Deliberate use of the `Assquack` prefix

### Feedback provided by the author

Use the `Assquack` prefix for the main domain and lifecycle objects, the root
configuration object, and the base exception. Exporting a type does not by
itself make it a core concept or require the prefix.

The agreed final set contains **11 prefixed classes: 10 core objects and one
base exception**:

| Group | Count | Classes |
| --- | ---: | --- |
| Core objects | 10 | `AssquackDefinition`, `AssquackRequest`, `AssquackRun`, `AssquackCollector`, `AssquackArtifact`, `AssquackStore`, `AssquackAsset`, `AssquackManifest`, `AssquackResult`, `AssquackConfig` |
| Base exception | 1 | `AssquackError` |

Supporting records, nested settings, policies, implementations, strategies,
registries, specific errors and warnings remain unprefixed, whether exported
or internal. Examples include `FileSystemDestination`, `ExportDestination`,
`DuckDBConfig`, `IngestionConfig`, `SchemaConfig`, `TableReference` and
`FragmentFile`.

Explicit change: rename `AssquackExportRecord` to `ExportRecord`, including the
manifest's type hint `tuple[ExportRecord, ...]`. Its fields remain unchanged.
The proposed `RetentionPolicy`, `ArtifactExpiredError` and
`AssetNameConflictError` remain unprefixed.

The committed baseline had 12 prefixed classes. The final set restores
`AssquackResult`, removes the prefix from `AssquackExportRecord`, and removes the
redundant `AssquackCallable` class. `AssquackDefinition.__call__()` resolves the
request and calls the existing pipeline directly. The separate wrapper was
unnecessary, not a required object boundary.

Maitland's original vision included a separate execution-callable concept. We
are deliberately leaving that class out of this implementation because the
actual wrapper only resolved a request and called the existing `run_pipeline()`;
it added no independent state, policy or capability. `AssquackDefinition.__call__()`
can perform those two steps directly. The pipeline still coordinates execution,
and `AssquackRun` still owns invocation state, so the separation of responsibilities
is preserved. This simplifies the implementation rather than rejecting the
original vision or merging execution state into the definition.

Status: **Implemented in the next pass.**

## Related Docs

- [Asset model scope](../epics/04-asset-model/01-object-boundaries.md): consolidated next-pass implementation contract and checklist.
- [Documentation index](../README.md): navigation and implementation tracking.
- [Potential defects](../potential-defects/README.md): deferred cache and run-ID concerns.
