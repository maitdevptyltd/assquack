# Definitions, Execution, Artifacts and Published Assets

Status: **Complete**
Last updated: 2026-12-07
Epic: 04 Asset Model
Phase: 01
Related docs: [Author feedback](../../reviews/2026-12-03-asset-model-feedback.md), [Retention change](../03-fragment-retention/01-table-scoped-retention.md), [Developer API](../../developer-api.md), [Storage Model](../../storage-model.md)

## Intent and Change Log

An asset is the maintained dataset. A definition describes how to update it;
an artifact holds one run's incoming data; a result records what a particular
call returned. Preserve that distinction through names, metadata and caching.

This records the completed second implementation pass on `refactor/asset-model`.
The [feedback document](../../reviews/2026-12-03-asset-model-feedback.md)
records the review and superseded proposals. The contracts below describe the
implemented final design, rather than the first refactor's behaviour.

| Date | Milestone | State |
| --- | --- | --- |
| 2026-12-02 | Original object-boundary scope authorised. | Historical scope. |
| 2026-12-03 | First refactor committed as `264b24f`, following `feat/table-fragment-retention`. | Committed baseline for comparing the two passes. |
| 2026-12-03 | Incorporated review feedback: result snapshots, cache-aware queries, staging retention, names, identity and prefix rule. | Implemented and independently reviewed; validation recorded below. |

The original implementation and its validation remain recorded in Git. The
second pass is implemented in the working tree for review, without a new commit.

## Scope and Constraints

Preserve the numbered resolve/materialize/stage/publish/export pipeline,
streaming ingestion, byte-based fragment splitting, buffering, DuckDB writing,
locking and transaction boundaries. Integrate changes through existing objects
and storage helpers; do not introduce another orchestration framework.

Keep Assquack standalone. MAD.Prefect and Maitland's original scope are references.
Preserve current-run DuckDB inference, including inferred JSON types, and
DuckDB-native query results. Exports remain compatibility artifacts.

Included: the contracts below, their metadata schema changes, tests and
developer documentation. Staging retention is now included, superseding the
first refactor's exclusion.

Excluded: implementing append or merge, rollback/replay, historical published
dataset snapshots, multi-process writers, unrelated benchmarks and the separate
external-consumption epic. Future merge/append examples explain the distinction
between incoming rows and total dataset rows; they do not expand write-mode scope.

Follow the pre-release policy: update contracts cohesively without compatibility
aliases or migrations. Require a fresh compatible database where necessary;
never delete existing user databases or files.

## Responsibilities and Naming Rule

Use the prefix for the main domain/lifecycle objects, root configuration and base
exception. Exporting a type does not itself justify a prefix.

The final set contains **11 prefixed classes: 10 core objects and one base
exception**.

| Class | Responsibility |
| --- | --- |
| `AssquackDefinition` | Function, declared options, templates and bound arguments; fluent configuration and execution entry points. |
| `AssquackRequest` | Resolved arguments, destination, names, mode, configuration and request identity. |
| `AssquackRun` | Invocation-local progress, timings, artifacts and failure information. |
| `AssquackCollector` | Stream supported function output into the existing ingestion path. |
| `AssquackArtifact` | One run's incoming data and its retained storage references. |
| `AssquackStore` | Database, configuration, metadata, staging, publication and transactions. |
| `AssquackAsset` | Current maintained dataset and query/export operations. |
| `AssquackManifest` | Publication metadata snapshot. |
| `AssquackResult` | Dataset, fixed publication snapshot and call-specific information. |
| `AssquackConfig` | Root configuration and nested settings. |
| `AssquackError` | Base exception. |

Supporting records, settings, policies, implementations, strategies, registries,
specific errors and warnings remain unprefixed, whether public or internal.
Rename `AssquackExportRecord` to `ExportRecord`; keep its fields unchanged.
Keep `RetentionPolicy`, `ArtifactExpiredError` and `AssetNameConflictError`
unprefixed. The baseline had 12 prefixed classes. This pass restores
`AssquackResult`, removes the prefix from the export record, and removes the
redundant `AssquackCallable` class. `AssquackDefinition.__call__()` resolves its
request and directly awaits the existing `run_pipeline()` function.

### Why there is no separate execution callable

Maitland's original vision included a separate execution-callable concept. We
are deliberately leaving that class out of this implementation because the
actual wrapper only resolved a request and called the existing `run_pipeline()`;
it added no independent state, policy or capability. `AssquackDefinition.__call__()`
can perform those two steps directly. The pipeline still coordinates execution,
and `AssquackRun` still owns invocation state, so the separation of responsibilities
is preserved. This simplifies the implementation rather than rejecting the
original vision or merging execution state into the definition.

## Definitions, Arguments and Calls

Keep `@asset` with its required table argument and optional keyword arguments.
Keep `name: str | None = None`; it names the dataset and defaults to the
resolved table name. Do not rename the decorator argument to `asset_name`.

Add `operation_name: str | None = None`. Omitted or `None` means the resolved
asset name. An explicit value distinguishes operations updating the same asset.
Keep `name` and add `operation_name` consistently on declaration fields and
`.with_options()`.

Preserve `.with_arguments()`, `.with_options()` and `.cache_first()` as
independent derived definitions. Binding never mutates the original, executes
the function or registers a request. Preserve original templates, partial
formatting, argument references and execution-time configuration resolution.
Apply function defaults before resolving the request.

Preserve nested definitions as arguments, recursive access to their bound
arguments and dotted template attributes. Explicit outer arguments retain their
precedence. A result passed as an ordinary argument can expose attributes such
as `{result.asset.name}`; do not invent automatic argument discovery on results.

Awaiting a decorated call returns `AssquackResult`. The input dispatcher must
also accept returned results as data inputs by unwrapping their `.asset`,
preserving composition when a function returns another decorated call's result.
Retain existing support for definitions, assets, artifacts and ordinary values.
Keep execution state local to each invocation.

## Returned Object Contracts

These are public-facing layouts. Collection bookkeeping fields not listed here
are not implicitly removed. `Path` is from `pathlib`; `datetime` is from
`datetime`.

### AssquackResult

| Attribute | Type hint | Meaning |
| --- | --- | --- |
| `asset` | `AssquackAsset` | Maintained dataset; queries read current data. |
| `manifest` | `AssquackManifest` | Fixed publication snapshot captured for this call. |
| `incoming_artifact` | `AssquackArtifact` | This execution's incoming data, or an empty artifact with `cached=True` on a cache hit. |
| `run_id` | `str` | Property returning `manifest.run_id`; not separately stored. |
| `cached` | `bool` | Property reading `incoming_artifact.cached`; not separately stored. |

Move `incoming_artifact` and `cached` from the asset to the result. A cache hit
reports the reused publication's run ID and adds no persisted run record.

### AssquackAsset

| Attribute | Type hint | Meaning |
| --- | --- | --- |
| `store` | `AssquackStore` | Database operations and configuration. |
| `table` | `TableReference` | Maintained table to query. |
| `name` | `str` | Stable registered dataset name. |
| `manifest` | `AssquackManifest` | Property fetching the latest publication snapshot. |

Keep `query()`, `to_df()`, `exists()` and `export()`. Remove duplicate
`request_id`, `definition_name`, `run_id`, `published_row_count` and
`config` shortcuts. Use `asset.manifest` and `asset.store.config`.
Do not add `asset.row_count` or `asset.latest_run_id`.

### AssquackArtifact

| Attribute | Type hint | Meaning |
| --- | --- | --- |
| `run_id` | `str \| None` | Fixed run identity once assigned. |
| `row_count` | `int \| None` | Incoming count once collected; rename `incoming_row_count`. |
| `complete` | `bool` | Whether collection completed. |
| `cached` | `bool` | Defaults to `False`; `True` marks an empty cache-hit artifact. |
| `store` | `AssquackStore \| None` | Database access once associated. |
| `staging_table` | `TableReference \| None` | That run's staging table, when available. |
| `fragments` | `list[FragmentFile]` | References to that run's raw files. |

Optional fields support artifacts before collection. Do not buffer the complete
dataset in memory or equate one artifact with one fragment. Release consumed
data when no longer needed. `query()` returns a native DuckDB relation over only
the retained typed staging table. Do not fall back to raw fragments or repeat
inference. Empty inputs query their actual empty staging table; unstaged artifacts
must be staged first.

A cache-hit artifact has `cached=True` and no run ID, store, staging table or
fragments. Its `query()` returns `None` immediately, without database or file
access. `result.run_id` still identifies the reused publication. The query return
type is `duckdb.DuckDBPyRelation | None`; real artifacts continue to query only
retained staging. Supplying the cached artifact as input contributes no rows;
supplying the whole cached result reads its maintained asset.

### AssquackManifest

| Attribute | Type hint | Meaning |
| --- | --- | --- |
| `database_path` | `Path` | DuckDB file location. |
| `table` | `TableReference` | Dataset described by this snapshot. |
| `run_id` | `str` | Publishing run. |
| `request_id` | `str` | Resolved request identity. |
| `asset_name` | `str` | Registered dataset name; replaces `definition_name`. |
| `operation_name` | `str` | Operation responsible for this publication. |
| `last_updated_at` | `datetime` | Successful publication timestamp; rename `materialized_at`. |
| `published_row_count` | `int` | Total rows measured at publication. |
| `exports` | `tuple[ExportRecord, ...]` | Export records associated with this publication. |

Keep `table` on asset and manifest: queries need a destination, and a saved
snapshot must identify its dataset. There is no separate manifest table.

Later publications must not change `result.manifest` or `result.run_id`.
Reading `result.asset.manifest` returns the current publication metadata.
A fixed metadata snapshot does not freeze table contents or prevent artifact
expiry. `last_updated_at` advances on successful publication, including no-op
data updates, and not on failed attempts. Database timestamp column renames
are not part of this decision.

Continue measuring the finished table's row count inside the publication
transaction. Incoming counts and published counts describe different things;
do not assume equality merely because replace mode commonly makes them equal.

## Querying and Success Checks

Restore the cache-aware `.query()` convenience on the decorated definition,
using the definition's direct delegation to the existing pipeline. Capture resolved
request identity, reuse a matching current publication when valid under the
applicable cache policy, and execute/update before querying when missing or stale.
Keep `AssquackAsset.query()` as direct access to the maintained dataset.

A previously successful run is insufficient for a cache hit if another request
has replaced the current publication. Preserve identity, freshness and table
availability checks. No new TTL default is specified here.

`result.asset.exists()` performs both checks internally: its maintained table
exists, and the current registered publishing run succeeded. A successful empty
table is valid. A failed update can leave the previous successful publication
available; failed exports do not undo publication.

The separate `result.published_successfully()` proposal was an agent
misinterpretation and is removed. The asset checks its live current publication,
not an older result's fixed run ID. Result snapshots remain unchanged. No extra
public method or duplicate run-ID shortcut is required. Detecting manual table
alterations is outside this requirement.

## Stable Asset Names

Persist the dataset name and expose it as `asset.name`. Multiple functions
updating one destination must agree on this name; their operation names may
differ. Successful publication updates its current run without renaming the asset.

Raise `AssetNameConflictError` before executing the function if the table is
already registered with a different asset name. Identify the table and both
names, with actionable guidance:

```text
Table 'sales.orders' is registered as asset 'orders',
but this definition specifies 'daily_orders'.
To name a different operation on this dataset, use
name='orders', operation_name='daily_orders'.
```

This is name consistency, not exclusive ownership by one function.

## Request and Run Identity

The baseline hashes the function's module/qualified name, resolved name and
bound arguments. Preserve those inputs and add destination, operation and mode.
The requested logical inputs are:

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

Resolve names, destination and defaulted arguments before hashing. Omitted
operation name and an explicit operation name equal to the asset name must
produce the same inputs.

For local DuckDB, use a consistently resolved database path, not a connection
attachment alias or Python config object's identity. Different databases are
different destinations. Separate config objects resolving to the same database,
schema and table do not inherently define different datasets.

Do not hash the entire configuration. Retention, memory limits, cache TTL and
export placement do not define a different data-production request. Write mode
does. Two datasets with the same operation name must remain distinct requests.

Keep the timestamp-based run-ID calculation. It inherits request distinctions
through `request_id`; store both resolved names on every fresh run as well.
Do not implement serializer, code-version or run-ID nonce changes in this pass;
see [deferred potential defects](../../potential-defects/README.md).

## Metadata Schema Changes from 264b24f

All tables remain under `assquack_meta`. This table describes the next pass;
the baseline's earlier `asset_name` to `definition_name` rename is superseded.

| Table | Required change | Retained meaning |
| --- | --- | --- |
| `assets` | Add `asset_name VARCHAR`. | One record per schema/table in this database, with current publishing `run_id`. |
| `requests` | Rename `definition_name` to `asset_name`; add `operation_name VARCHAR`. | Keep `request_id`, destination fields, mode and `definition_signature`. |
| `runs` | Add `asset_name VARCHAR` and `operation_name VARCHAR`. | Keep `request_id`, destination, config snapshot, counts and diagnostics. |
| `exports` | No additional name columns. | Keep run/request associations and export details. |

Names are resolved and required on new records. Keep database count columns
`incoming_row_count` and `published_row_count`; the artifact's Python
`row_count` rename does not rename either column. Keep existing timestamp columns.
Manifests assemble publication metadata through the store.

Preserve the fragment-directory layout, including the existing `asset_id=`
physical path label. Expanded identity inputs naturally change hashes for new
requests; do not relocate existing files or add a filesystem migration.

## Retention and Artifact Expiry

Add `AssquackConfig.retention: RetentionPolicy`. The type and defaults are
agreed; these are the implemented configuration field spellings from review:

| RetentionPolicy field | Type | Default runs retained |
| --- | --- | ---: |
| `successful_staging_runs` | `int` | 1 |
| `failed_staging_runs` | `int` | 3 |
| `successful_fragment_runs` | `int` | 0 |
| `failed_fragment_runs` | `int` | 3 |

Move `ingestion.fragment_successful_runs_retained` to
`retention.successful_fragment_runs` and
`ingestion.fragment_failed_runs_retained` to
`retention.failed_fragment_runs`. Staging counts are new.

Each allowance applies across requests updating the same destination database,
schema and table. Failed staging is retainable only if it was created. Preserve
saved configuration needed for cleanup, active-run protection, file ownership
checks and warning-only cleanup failures. A failed replacement must preserve
the committed asset.

Retain run-specific staging independently from the maintained table. The latest
successful incoming data must remain queryable with the default zero successful
fragments. Older artifacts may expire; holding a Python reference does not
prevent cleanup. Keep recorded run ID and row count after backing data expires.

Raise `ArtifactExpiredError` when retention removed the staging table needed for
an artifact query, even if raw fragments remain as diagnostic evidence. Identify
the run and explain expiry. Do not relabel database
access errors or unrelated failures as expiry. No measured storage or speed
improvement is claimed.

## Implementation Checklist

- [x] Restore `AssquackResult` and implement the four object layouts and snapshot semantics.
- [x] Restore cache-aware definition queries; preserve direct asset queries.
- [x] Preserve composition by accepting results as data inputs and retain argument/template behaviour.
- [x] Add stable asset registration, optional operation names and `AssetNameConflictError`.
- [x] Extend request identity without dropping existing inputs; retain the run-ID algorithm.
- [x] Apply request/run/asset metadata changes together.
- [x] Add `RetentionPolicy`, retained staging and `ArtifactExpiredError`.
- [x] Make asset `.exists()` combine table presence and current publication success.
- [x] Remove the redundant callable class; delegate directly from the definition.
- [x] Rename the manifest timestamp and export record; enforce the 11-class prefix rule.
- [x] Update developer concepts, API, examples, lifecycle, storage and configuration docs.
- [x] Complete relevant tests and checks; record next-pass validation separately from baseline.

## Acceptance and Validation

Use synthetic local data. Cover two successive updates: the first result keeps
its run and manifest while its asset reads the latest table. Verify that cache
hits return the reused run, an empty artifact with `cached=True`, and no new persisted run.

Cover cache-aware query hit, stale/missing publication and publication replaced
by another request. Verify composition, independently bound definitions, nested
arguments, dotted asset-name templates and invocation-local execution state.

Verify same-table name conflicts fail before function execution; distinct
operations on one named asset succeed. Verify database/schema/table, asset name,
operation, function, arguments and mode affect identity as specified, while
equivalent resolved config destinations and operational settings do not.

Cover zero/default/custom retention counts, staging-only queries, failures before
and after staging, old artifact expiry, preserved metadata, active runs and
caller-owned files. Retain streaming, rollback, schema, export and final-table
count tests. Test `.exists()` against table presence and current publication success together,
including empty publications and failed refreshes/exports.

Run the repository's relevant offline pytest suite, Ruff lint/format, Pyright,
documentation-link check and `git diff --check`. Put temporary test outputs
under `.tmp/asset-model/`. Inspect Markdown tables for escaped type-union pipes.
Report failures and unavailable checks rather than marking them passed.

### Second-pass implementation and validation

Completed on 2026-12-03. Independent correctness/readability review found no
remaining actionable issue in that pass. The subsequent staging-only correction
is recorded below; artifact queries no longer read fragments or repeat inference.

- Full offline suite: **548 passed, 8 skipped**, using
  `poetry run pytest -q -p no:cacheprovider
  --basetemp=.tmp/asset-model/worker-full02 --tb=short`.
- Final focused verification after test typing assertions: **29 passed**.
- Whole-repository Pyright: **0 errors, 0 warnings**, using the Poetry Python.
- Ruff lint and formatting checks pass. Local documentation links and
  `git diff --check` pass.
- The eight skips are optional pandas/PyArrow input cases; these dependencies
  are not installed. NumPy and pytz were installed into the existing test
  environment, without changing package dependency declarations.
- Two stale authentication test expectations now verify propagation of the exact
  native exception and preserve the no-fallback assertion. Authentication
  implementation behaviour was not changed.

Implementation adds internal `runs.fragments_pruned BOOLEAN` and
`runs.staging_pruned BOOLEAN` flags, defaulting to false. Only `staging_pruned`
determines artifact query expiry; `fragments_pruned` prevents repeatedly selecting
already-cleaned fragment runs. Dropping a retained staging table and
marking it pruned happen in one transaction. Staging allowances count only
existing tables; failures before staging consume no staging slot.

The result snapshot is captured while the publication/export lock is held. Name
consistency is checked before function execution and again within publication,
so two overlapping first writers cannot rename the newly registered asset.
Tests cover these scenarios alongside cache-aware queries, incoming-data expiry,
composition, identities, operation templates and publication status independent
of export status. The later existence/callable correction is recorded below.

### Staging-only correction

The author confirmed the original requirement: artifact queries read only their
retained typed staging table. Removed raw-fragment fallback, repeated inference
and the fabricated empty relation. Retained raw files are diagnostic evidence;
they do not keep an artifact queryable after staging retention expires.

Only `staging_pruned` determines `ArtifactExpiredError`. Missing staging without
that cleanup record preserves DuckDB's native error. Artifacts without a staging
reference receive a clear staging-required error; ordinary explicit input
artifacts still flow through collection and staging normally.

Targeted validation on 2026-12-03: **52 passed** across `test_asset_model.py`,
`test_asset_model_feedback.py` and `test_fragment_retention.py`. Coverage includes
empty and nonempty artifacts with pruned staging but retained fragments, queries
independent of raw evidence, native missing-table errors, unstaged artifacts and
composition. Targeted Pyright reports **0 errors, 0 warnings**; Ruff lint/format,
documentation links and diff checks pass. The reviewer independently passed
**8 targeted tests** and found no remaining actionable issue. The full suite was
not rerun for this correction; its earlier results above describe the prior pass.

### Existence and execution-wrapper correction

The author clarified that the two-step existence requirement means one public
`asset.exists()` method with two internal checks: physical table presence and a
successful current registered publication. The added public
`result.published_successfully()` method was an agent misinterpretation and has
been removed, along with its unused store helper. Empty successful datasets are
valid, and a failed refresh or export does not invalidate a retained successful
publication. The asset follows its current publication; result snapshots remain
fixed.

Removed the redundant `AssquackCallable` module/class/export. The definition now
resolves its request and directly awaits the existing pipeline. The reason for
this deliberate simplification of Maitland's original execution-callable concept
is recorded under "Why there is no separate execution callable" above. The final
prefix count is **11: ten core objects plus the base exception**.

Targeted validation on 2026-12-03: **76 passed** across asset model/feedback,
asset options, request snapshots, run stages and definition-query tests. Targeted
Pyright reports **0 errors, 0 warnings**; affected-file Ruff lint/format,
documentation links and diff checks pass. The reviewer independently passed
**12 targeted tests**. No full-suite rerun was performed for these two fixes.

### Cache-hit artifact correction

On 2026-12-07, cache hits were changed to return an empty
`AssquackArtifact(cached=True)` instead of `None`. Its query returns `None`
immediately, without storage access or a run identity; the result retains the
reused publication identity. Explicit cached-artifact inputs contribute no rows,
while whole cached-result inputs continue to read the maintained asset.

Targeted validation: **40 passed** across asset model, feedback and cache tests.
Affected-file Pyright reports **0 errors, 0 warnings**; Ruff lint/format,
documentation links and diff checks pass. The reviewer independently passed
**7 targeted tests** and found no actionable issue. No full-suite rerun was performed.

### Historical baseline validation

The first refactor recorded **532 passed, 8 skipped, 5 failed** on 2026-12-03.
Its report attributed the failures to two authentication exception expectations,
two missing NumPy dependencies and one missing pytz dependency; skips required
optional pandas or PyArrow. It also recorded Pyright with no errors/warnings,
Ruff lint/format passes, and passing documentation-link/diff checks.
These are historical results from the first pass, not validation of this scope
or evidence about the current working tree.

## Related Docs

- [Author feedback](../../reviews/2026-12-03-asset-model-feedback.md): review decisions and explicit proposed spellings.
- [Asset concepts](../../asset-concepts.md): developer-facing concepts to update during implementation.
- [Lifecycle](../../materialization-lifecycle.md): pipeline and transaction contracts to preserve.
- [Configuration](../../configuration.md): nested settings and saved run configuration.
- [Potential defects](../../potential-defects/README.md): deferred serialization, code-change caching and timestamp collision concerns.
- [MAD.Prefect reference](../../mad-prefect-reference.md): historical comparison, not a runtime dependency.
