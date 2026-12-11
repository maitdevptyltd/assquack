# Asset Metadata and Request Identity

Status: **Complete**
Last updated: 2026-12-11
Epic: 05 Asset Metadata
Phase: 01
Related docs: [Storage model](../../storage-model.md), [Configuration](../../configuration.md), [Exports](../../exports.md)

## Intent

Give maintained assets identities derived from their names and table locations, make metadata names clear, and
record configuration changes without preventing callers from changing config.
Review all four metadata tables with Rowan before implementation.

Branch: `refactor/asset-metadata`, based on `feat/prototype` at
`5ecfae8fd02f83bd827d3335ced24f6839e57b58`.
Implementation is in progress with independent correctness and simplicity review.

## Approved assets table

| Column | Type | Meaning |
|---|---|---|
| asset_id | VARCHAR | Deterministic hash of asset name, schema name and table name. |
| asset_name | VARCHAR | Registered asset name. |
| schema_name | VARCHAR | Current destination schema. |
| table_name | VARCHAR | Current destination table. |
| latest_published_run_id | VARCHAR | Latest run that published this table; renamed from run_id. |
| config | JSON | Last-used configuration, recorded rather than locked. |

Primary key changes from (schema_name, table_name) to asset_id. Retain the existing uniqueness of (schema_name, table_name) as a unique constraint. Add a separate unique constraint on asset_name within the database: one dataset per asset name.
Changing asset name, schema or table produces a new asset identity. This supersedes the earlier permanent-UUID and rename-preservation proposal. See [Identity derivation](../../asset-identity.md).

### Approved assets changes from current schema

- Add asset_id as VARCHAR, derived from asset name, schema and table; use it as the primary key.
- Retain asset_name, schema_name and table_name.
- Rename run_id to latest_published_run_id without changing its publication-pointer meaning.
- Add config JSON for last-used configuration; warn on changes, apply them and update the record.
- Retain the old composite primary key's schema/table uniqueness as a unique constraint.
- Add independent asset_name uniqueness within the database.
- The full assets schema and these constraints were approved on 2026-12-09.

## Agreed configuration behaviour

Keep the existing global/environment defaults and definition/call overrides.
Compare a run's config with the asset's recorded config. If it differs, warn,
allow the run to use the new config, and update the asset's recorded config.
Do not reject configuration changes or silently ignore overrides.
Retain runs.config as the historical configuration for each execution.
Lower retention limits may prune history retained by previous configurations.

Record changed setting names without exposing credentials or sensitive values.
Exact update timing, comparison normalization, cache-hit behaviour and concurrent
writer handling remain implementation design points to review.
No separate locked retention policy or settings column is currently proposed.

## Approved requests table

| Column | Type | Meaning |
|---|---|---|
| request_id | VARCHAR | Request hash and primary key. |
| asset_id | VARCHAR | Maintained asset targeted by the request. |
| operation_name | VARCHAR | Operation writing to the asset. |
| definition_signature | VARCHAR | Recorded callable signature. |
| materialization_mode | VARCHAR | Mode supplied through the decorator. |
| first_materialized_at | TIMESTAMPTZ | First successful publication for this request. |
| last_materialized_at | TIMESTAMPTZ | Latest successful publication for this request. |

Approved: replace asset_name, schema_name and table_name with asset_id.
The full requests schema above was approved on 2026-12-09. Primary key remains request_id. Database path is removed from request identity; it still selects the database to open.

Approved identity decisions: use MD5 for asset_id, request_id and run_id, each stored as 32 hexadecimal characters (2026-12-10). Retain the agreed identity inputs; change request hashing from SHA-256 to MD5. Remove resolved database path from the request hash.
Use the derived asset_id in place of asset name, schema and table as well.
Retain function identity, operation name, mode and bound arguments in the hash.
Configuration changes such as retention or memory budgets must not create a
new request identity or independently invalidate the cache.

The configured database path still selects the database to open. A new empty
database has no previous asset or cache. Moving or copying an existing database
preserves its stored identities, data and history. Cache reuse reads the
published table and publication metadata, not retained staging or fragments.
Existing cache enablement, expiry and current-publication checks must remain.

### Approved requests changes from current schema

- Retain request_id as primary key, with the revised hash inputs described above.
- Add asset_id as VARCHAR referencing assets.
- Remove asset_name, schema_name and table_name; obtain those details through asset_id.
- Retain operation_name, definition_signature, materialization_mode,
  first_materialized_at and last_materialized_at.
- Remove database path from request identity; it is not a column in the current requests table.
- Retain function identity, operation name, write mode and bound arguments in request identity.

## Approved fragment path correction

Rename the fragment directory component from `asset_id=<request_id>` to
`request_id=<request_id>`. It contains the request ID and must be labelled
accurately. This is not a change to use the new asset ID in that
component. Retain the existing asset-name and run-ID components:

```text
<fragment_root>/database_id=<database_id>/asset=<safe_asset_name>/request_id=<request_id>/run_id=<run_id>/
```

Update path construction, cleanup, tests and documentation consistently.
Follow the existing pre-release rule: do not add legacy-path compatibility or migrations. Do not rename or delete existing live fragment folders. Any eventual operational transition is separate from this refactor.

## Approved pipeline diagnostics and cleanup behaviour

Record meaningful pipeline stage outcomes in one `pipeline_status` JSON column:
resolve, materialize, stage, publish, export and cleanup. Each entry records its
status and, on failure, its error type and message. Distinguish unstarted,
running, success, failed and skipped stages. Do not create a column per stage
or persist easily derived filesystem facts just for implementation convenience.

Cleanup remains in the pipeline's finally path and is a reported step. A cleanup
failure must fail the overall execution, not merely log a warning and return
success. If export and cleanup both fail, retain both stage errors and preserve
the original failure. Successful publication remains recorded and valid even
if export or cleanup fails afterward. Lower-level cleanup helpers must propagate
failures rather than swallowing them before the pipeline can record them.

Remove fragments_owned and its bookkeeping; determine fragment directory
existence from the filesystem. Match paths to run IDs before applying retention
so attempts with no directories do not consume retained-directory allowances.
This is a cleanup redesign, not merely deletion of the current SQL filter.

## Runs table and approved pipeline status

| Column | Type | Meaning |
|---|---|---|
| run_id | VARCHAR | Execution ID and primary key. |
| request_id | VARCHAR | Request executed. |
| asset_id | VARCHAR | Asset being executed; copied from the request for direct diagnostic queries. |
| runtime | TIMESTAMPTZ | Execution start time. |
| materialized_at | TIMESTAMPTZ | Successful publication time, if publication occurred. |
| duration_ms | BIGINT | Execution duration, including cleanup. |
| incoming_row_count | BIGINT | Rows in the incoming artifact. |
| published_row_count | BIGINT | Rows in the resulting published table. |
| config | JSON | Configuration used by this execution. |
| pipeline_status | JSON | Stage outcomes and stage-specific errors, including cleanup. |

The reviewed runs schema and subsequent asset_id and operation_name decisions are approved. Runs reference requests through request_id; requests reference assets through asset_id. Approved on 2026-12-10: retain asset_id directly on runs for convenient asset-specific diagnostic queries without joining through requests. Populate it from the request asset_id so both agree. Do not duplicate asset_name, schema_name or table_name on runs; obtain those from assets. Stage diagnostics
replace status, export_status, outcome, failed_stage, error, error_type and
error_message as separate columns. Overall outcome is derived from stage results.
Keep publication diagnostics transactionally consistent with published data.

Approved: remove fragments_pruned and staging_pruned. Fragment and staging pruning are work performed by cleanup; report their execution through pipeline_status.cleanup rather than separate deletion flags. Inspect
actual files and DuckDB tables for availability rather than store deletion flags.
Do not conflate missing data with proof that retention deleted it. Review artifact
query errors and retention selection when implementing this change. These flags
are not pipeline outcomes and should not just be moved into pipeline_status.

### Execution records

Every registered call, including a cache hit, has its own diagnostic run row.
Cache hits skip materialize/stage/publish and retain the original publication
pointer and timestamp. This prevents retry export/cleanup diagnostics from
overwriting the original publishing run. Asset config changes are recorded and
warned about but do not bypass existing shared DuckDB engine constraints.

### Approved pipeline_status structure

Each of resolve, materialize, stage, publish, export and cleanup has a status:
unstarted, running, success, failed or skipped. Every failed stage also includes
its own error_type and error_message. Successful or skipped entries do not need
error fields. Preserve errors from multiple failed stages independently.

```json
{
  "resolve": {"status": "success"},
  "materialize": {"status": "success"},
  "stage": {"status": "success"},
  "publish": {"status": "success"},
  "export": {
    "status": "failed",
    "error_type": "PermissionError",
    "error_message": "Access denied writing the export."
  },
  "cleanup": {
    "status": "failed",
    "error_type": "PermissionError",
    "error_message": "Access denied deleting a fragment file."
  }
}
```

Approved on 2026-12-09: cleanup status covers fragment and staging pruning.
A failed cleanup identifies a cleanup problem for investigation; it does not
claim which historical files or tables still exist. No separate fragments_pruned
or staging_pruned columns, and no equivalent flags relocated into JSON.
Any failed stage makes the overall execution fail. Successful publication remains
valid even if export or cleanup subsequently fails.

Approved on 2026-12-10: remove operation_name from runs. Obtain it by joining runs.request_id to requests.request_id. Retain the separately approved runs.asset_id for direct asset diagnostic queries. The pipeline JSON and pruning-column decisions are approved.

## Table review outcome

- runs: reviewed decisions are approved above.
- exports: approved below; link to the asset through the run and request records.
- Assets register before requests/runs; latest_published_run_id remains null until first publication.
- Asset identity is derived before request identity; neither depends on database file path.

## Approved exports table

Approved by Rowan on 2026-12-10.

| Column | Type | Meaning |
|---|---|---|
| export_id | VARCHAR | Random UUID identifying a completed export record; primary key. |
| run_id | VARCHAR | Publishing run whose data was exported; links through request to asset. |
| alias | VARCHAR | Caller export declaration, including pipe-separated formats if supplied. |
| uri | VARCHAR | Logical output path; use assquack:// for logical relative paths. |
| resolved_uri | VARCHAR | Actual destination used for the file write. |
| destination_fingerprint | VARCHAR | Destination-settings hash used in completed-export checks. |
| format | VARCHAR | Output format. |
| options_json | JSON | Writer options used for this export. |
| file_details | JSON | Initially an empty object; reserved for optional future file measurements. |
| created_at | TIMESTAMPTZ | Time the completed export record was inserted. |

### Approved changes

- Remove request_id; retrieve it through run_id.
- Remove role and its default/legacy label plumbing. Preserve independent
  outputs from pipe expansion; runtime behaviour does not depend on role.
- Remove row_count; obtain it from runs.published_row_count through run_id
  when presenting export metadata. It was not an independent file measurement.
- Replace the unused byte_count and content_hash columns with file_details JSON.
- Keep created_at as a top-level record timestamp, not a file property.

### File details compatibility contract

Write file_details as an empty JSON object (`{}`) initially. Do not calculate
file sizes, content hashes or other measurements as part of this refactor.
The column is deliberately available for future optional file information.
Adding keys later should not require new table columns or rebuilding existing
downstream databases. Readers must tolerate absent optional keys and ignore
unknown keys; future additions must preserve existing field meanings and types.
This is additive JSON extensibility, not a promise that arbitrary incompatible
JSON changes are safe. Existing empty objects remain valid.

## Approved Assquack export alias naming

Decision by Rowan, 2026-12-09: replace the logical export scheme `mad://` with
`assquack://`. Assquack is a public standalone repository and does not depend
on MAD.Prefect. Its public terminology must use Assquack naming rather than
carry MAD.Prefect-specific language into its API.

Use the exact spelling `assquack://`. Update export target parsing, generated
logical URIs, metadata examples, tests and active public documentation together.
Relative export paths must produce `assquack://` logical URIs. Explicit
`assquack://` aliases resolve against the configured export destination.
Actual writes continue through DuckDB to the resolved native destination;
this naming change does not introduce a custom filesystem or MAD.Prefect dependency.

Historical source records and clearly identified MAD.Prefect reference material
may describe the old spelling accurately. Do not rewrite historical quotations
as though the new spelling was used originally. The older compatibility rationale
does not override this decision. Do not add a legacy alias without an explicit
requirement; follow the repository's pre-release compatibility guidance.

## Export bug recorded

Current automatic export resolution silently produces no outputs when the
asset decorator supplies export but config.exports is None. Rowan confirmed
this is a bug to address in this refactor. Approved on 2026-12-10: raise ExportError during resolution, before ingestion, when an export is requested without a configured destination. Explain the missing configuration in the error. Do not silently discard the requested export.

## Scope boundaries

- No new Dataset class or replacement decorator API has been approved.
- Rename-preserving identity is no longer proposed. Changed asset names or table locations produce a new identity. Retain the existing AssetNameConflictError for a different asset name targeting an already registered schema/table. Multiple definitions use the same asset name and distinct operation names. This is resolved, not an open design question.
- Append and merge implementation and per-mode retention defaults are not approved
  implementation scope here; only replace currently passes runtime validation.
- Do not change deployments, activate schedules, access customer data, or delete
  any database as part of this documentation work.
- Approved on 2026-12-10: accept the metadata schema and identity changes as breaking changes. No backward-compatibility migration or downstream compatibility work is required for this refactor. Existing-database handling is resolved, not an outstanding decision. This does not authorize deleting databases or create another Namely cleanup task.

## Outstanding user decisions

None. The missing-export-destination decision is approved above. The reviewed design decisions are resolved, implemented and validated offline.

Existing-database and existing-fragment-path compatibility are explicitly resolved: breaking changes accepted,
no compatibility migration or old fragment-path support is required. Do not reintroduce either as an open task.

## Operation-name usage rationale

Documented the [hourly merge and nightly replacement example](../../developer-examples.md#operation-names-for-one-dataset): one asset name/table, distinct operation names. This explains existing operation_name intent; merge/append remain future functionality and scheduling remains external.

## Implementation checklist

- [x] Create isolated branch from merged feat/prototype.
- [x] Record approved assets schema and configuration behaviour.
- [x] Record request identity decisions.
- [x] Approve complete assets and requests schemas.
- [x] Approve exports schema, including initially empty file_details JSON.
- [x] Remove runs.operation_name; retrieve it through request_id.
- [x] Settle missing-export-destination behaviour: ExportError during resolution before ingestion.
- [x] Implement approved metadata and request identity changes.
- [x] Fix requested-export-without-destination behaviour.
- [x] Replace mad:// logical export naming with assquack:// in code, tests and active docs.
- [x] Add offline tests for identities, cache behaviour, config warnings and exports.
- [x] Update developer documentation for the approved breaking changes.

## Validation

Validated on 2026-12-10 with Python 3.13 and DuckDB 1.5.2, using the local
Assquack Poetry environment:

- Full offline pytest suite: 562 passed, 8 skipped (optional pandas/pyarrow absent).
- Reviewer-owned regression set: 37 passed independently.
- Ruff check src/tests: passed; format check: 93 files already formatted.
- Pyright with the Assquack interpreter: 0 errors, 0 warnings.
- git diff --check: passed.
- Markdown link checker: only nine existing historical references to the
  uninitialised MAD.Prefect submodule fail; no new missing targets reported.
- Independent correctness and simplification review: no remaining blockers.

No live services, customer databases, credentials or .env files were accessed.
No migration, deployment, commit or push is included.

## PR review follow-up: cleanup entry failure

Fix resource release when recording the start of cleanup fails. Release prepared
exports and the cache-hit database lock even if the cleanup stage cannot start,
while preserving the original exception. No metadata or public API changes.
Completed on 2026-12-10. Four regression cases cover fresh execution, a cache
hit, an earlier export failure and an additional resource-release failure.
They verify prepared destinations are released and another thread can acquire
the database lock.

- Targeted lifecycle, run-stage and cache suite: 51 passed.
- Independent reviewer lifecycle and run-stage suite: 36 passed.
- Scoped Ruff lint/format and Pyright checks passed (0 errors, 0 warnings).
- Git whitespace checks passed. Correctness and simplicity review approved.
- Changes staged only; no commit, push or live-system changes.

## PR review follow-up: database fragment isolation

Approved on 2026-12-10: add a deterministic database ID derived from the
normalized absolute database path to each resolved fragment directory. Keep
request and run identity unchanged. Persist that effective directory in run
configuration so retention uses the same namespace, including historical roots.
Remove exclusive run-directory creation without restoring ownership metadata
or collision-specific cleanup state. See the
[review record](../../reviews/2026-12-10-fragment-path-collisions.md) for evidence,
the supported execution argument and requirements for subsequent reviews.

Implemented and validated offline on 2026-12-10:

- Full suite: 571 passed, 8 optional pandas/pyarrow skips.
- Scoped Ruff lint/format and Pyright passed (0 errors, 0 warnings).
- Git whitespace check passed. Markdown links have only the nine existing
  historical missing-submodule references.
- Independent reviewer: 11 selected tests passed; correctness and simplicity approved.
- No commit, push or live-system changes.

## PR review follow-up: skipped-stage state writes

Record a failed diagnostic write when a cache hit marks materialization, staging
or publication skipped. Reuse the run's existing failure handling so the caller
receives the original exception and later cleanup cannot persist an apparently
successful run. Preserve the cached publication and release prepared resources.
Completed on 2026-12-10. Three regressions reproduced the original defect for
materialize, stage and publish skipped writes, then passed with the fix. They
verify the original exception, failed persisted diagnostics, preserved cached
publication, destination release and database lock release.

- Targeted lifecycle, run-stage and cache suite: 54 passed.
- Scoped Ruff lint/format and Pyright passed (0 errors, 0 warnings).
- Git whitespace check passed.
- Independent reviewer: 10 selected tests passed; correctness and simplicity approved.
- No commit, push or live-system changes.

## PR review follow-up: fragment retention discovery

Approved on 2026-12-11: discover remaining fragment run directories and match
those to eligible catalog runs, instead of checking each historical run path.
Exclude skipped materializations. Keep saved roots, current/completed eligibility,
success/failure ordering and existing deletion safety checks. No ownership
metadata or cleanup flags are added. Catalog queries still examine run history, and in-memory matching scales with
eligible records; filesystem work scales with distinct saved root/asset locations and
existing request/run folders, including empty request folders left by pruning.
Implemented and validated offline on 2026-12-11:

- Initial full suite: 578 passed, 8 optional pandas/pyarrow skips.
- Review replaced glob discovery with `iterdir` so directory-listing errors
  propagate rather than being suppressed. Both asset and request listing-error
  regressions preserve publication and record cleanup failure.
- Final focused retention, metadata, run-identity and cache suite: 63 passed.
- Regression checks observe two directory listings and no per-run existence
  probes with either zero or 250 historical runs whose folders are absent.
  Separate cases cover skipped-materialization roots and unknown/active requests.
- Scoped Ruff lint/format and Pyright passed (0 errors, 0 warnings).
- Git whitespace check passed. Markdown links have only the nine existing
  historical missing-submodule references.
- Independent reviewer: 18 selected tests passed, including a direct denied-listing
  reproduction; correctness and simplicity approved.
- Prepared for staged user review; no commit, push or live-system changes.

## Related Docs

- [Previous asset model scope](../04-asset-model/01-object-boundaries.md)
- [Developer API](../../developer-api.md)
- [Storage model](../../storage-model.md)
- [Configuration](../../configuration.md)
- [Exports](../../exports.md)
