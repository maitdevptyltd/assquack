# Fragment Retention by Published Table

Status: **Complete**
Last updated: 2026-12-02
Epic: 03 Fragment Retention
Phase: 01
Related docs: [Storage Model](../../storage-model.md), [Configuration](../../configuration.md), [Materialization Lifecycle](../../materialization-lifecycle.md)

## Intent

Base the fragment retention policy on the published table rather than the asset
identity, which includes the arguments passed to the asset.

Currently, Assquack keeps fragments from one successful run and three failed runs
for each asset identity. Passing different arguments on each run creates a new
identity each time. Each identity keeps its own fragments, even when every run
replaces the same table. Disk usage can therefore keep growing without any
increase in the number of tables.

Under the proposed policy, those runs share one retention allowance for the table.
After repeated successful replacements of the same table, Assquack keeps only the
latest successful run's fragments by default, regardless of changes to arguments.

Implemented and reviewed, including the nested configuration snapshot revision,
on 2026-12-02. Validation results are recorded below.

## Proposed Behaviour

- Apply retention per destination table, identified by its database, schema and
  table name. All assets writing to that table share the same allowance, regardless
  of their names or arguments. Use the same name-matching rules as publication.
- Keep separate allowances for different databases, schemas and tables. When a
  table name contains argument placeholders, use the final table name after those
  placeholders have been filled in.
- Keep fragments from the latest successful run and the latest three failed runs
  by default. Make both counts configurable.
- Keep asset identity for caching and for identifying which asset and arguments
  produced a run. The change does not alter caching or fragment folder names.
- Continue running cleanup at the end of an invocation. Use that invocation's
  configuration to decide how many runs to keep for the table. Assets writing to
  the same table should use the same settings; conflicting settings are not merged.
- Apply the policy to earlier runs recorded with the current metadata schema the
  next time cleanup runs for their table. This change does not add a background cleanup job.

## Configuration

Add these fields to `IngestionConfig`. Allow them to be set directly in Python
or through environment variables:

| Field | Environment variable | Default |
| --- | --- | --- |
| `fragment_successful_runs_retained` | `ASSQUACK_INGESTION__FRAGMENT_SUCCESSFUL_RUNS_RETAINED` | `1` |
| `fragment_failed_runs_retained` | `ASSQUACK_INGESTION__FRAGMENT_FAILED_RUNS_RETAINED` | `3` |

Each value must be a whole number of zero or more. Zero means delete that category's
fragments after the run finishes. Reject negative numbers, fractions and invalid
text when loading the configuration.

These settings count runs, not individual files. Keeping one run means keeping
all of its fragment files.

## Cleanup Rules

Use the database's asset and run records to find all runs that wrote to the table.
Only runs with Assquack-owned fragments count towards the retention allowance.
For each run selected for deletion, find its own fragment folder using its asset
name and identity, rather than those of the run performing cleanup.

Each run saves its selected configuration in a nested `config` JSON field when
it starts. Home, database, fragment and temporary storage paths include their
resolved defaults and are saved as absolute paths. Cleanup reads
`config.ingestion.fragment_directory` directly, without rebuilding configuration
from the current environment. New configuration fields fit inside the snapshot
without requiring more database columns. Private export runtime state is excluded
by ordinary model serialization.

Resolved schema and table remain separate run fields: these come from the asset's
destination declaration, not its configuration. Both the destination and saved
configuration remain unchanged if a later run uses different settings. Fragment
ownership is still claimed only after the run directory is created successfully.

Following the repository's pre-release policy, no metadata migration is added.
Older databases missing these fields fail the existing compatibility check and
need a fresh database path. Their files and data are left intact. Existing-history
tests cover earlier runs recorded with the current schema.

Count a run as successful if it published its table successfully, even if its export
failed afterwards. Choose the latest successful runs by publication time and the
latest failed runs by start time. Use a consistent ordering when timestamps match.

Do not delete fragments while their run is still active, including while it is
exporting. Detect interrupted runs for the same table across asset identities, so
changing arguments does not leave abandoned fragments permanently exempt from
cleanup.

Keep the existing file-deletion protections: check that Assquack owns the files,
reject paths redirected through links, and preserve locking. If cleanup fails,
log a warning without changing the run's result.

Cleanup removes fragments only. It must leave database tables, metadata, exports
and files supplied by callers untouched. A failed replacement keeps the latest
successful run's fragments unless successful-run retention is set to zero.
Setting it to zero still leaves the published table intact.

## Append, Merge and Disk Limits

Continue applying retention per table if append and merge are added later. In
those modes, retained fragments describe individual writes; they do not contain
all the data accumulated in the table. Implementing append, merge or restoring
whole tables from fragments is outside this change.

A run limit is not a disk-size limit. A single run can produce large files, and
many tables can each retain their own runs. Active runs and failed cleanup can
also use additional space. Tables that are never run again receive no further
cleanup under this proposal.

Disk-size limits, age-based deletion, background cleanup and optional retention
per asset identity are outside this scope.

## Implementation Checklist

- [x] Add the two configuration fields and environment variables, with validation.
- [x] Find and delete older fragments across all identities writing to a table.
- [x] Locate each run's original fragment directory safely.
- [x] Protect active runs and handle interrupted runs across identities.
- [x] Update the lifecycle, storage and configuration docs and relevant examples.
- [x] Add tests and run the project checks.

## Acceptance and Validation

Tests must verify:

- Different arguments and different assets writing to one table share
  the same retention allowance.
- Different databases, schemas and final table names have separate allowances.
- Custom counts, zero and invalid settings behave as described above.
- Equal timestamps and export failures do not change which runs should be kept.
- Active runs remain protected and interrupted runs become eligible for cleanup.
- Cleanup handles different fragment directories and deletion failures safely.
- Existing run records are included, and caching, published data, metadata,
  exports and caller-owned files are unaffected.

During implementation, run the relevant pytest tests, Ruff, Pyright, the
Markdown link checker and `git diff --check`. Use offline synthetic data.

### Results - 2026-12-02

- Focused retention and configuration tests: **67 passed**, including nested configuration
  serialization, resolved default paths, unchanged snapshots after configuration
  edits, cleanup after working-directory changes, and rejection of older metadata
  schemas without deleting published data.
- Full suite: **520 passed, 8 skipped, 5 failed** before the final three schema
  rejection tests and two configuration-snapshot tests were added. All five failures also reproduce against unchanged
  HEAD source in an isolated local checkout under `.tmp/table-retention/baseline`.
  Two authentication tests expect `ExportError` but receive `RuntimeError`;
  two DuckDB callback tests lack NumPy; one request test lacks pytz. Skips are
  optional pandas/PyArrow cases. These are unrelated to fragment retention.
- Ruff lint passes. Formatting passes for all changed Python files. The full
  formatting scan reports only four untouched files with existing line-ending
  differences: pipeline `publish.py` and `stage.py`, `test_cache.py` and
  `test_publication_identity.py`.
- Pyright: **0 errors**, using the Poetry environment's explicit Python path.
- Markdown links and `git diff --check` pass. Terminology scan reports only
  existing downstream-infrastructure and historical references.
- Independent review found no remaining correctness or readability issues and
  no unnecessary defensive machinery.

Tests used synthetic local data. Windows sandbox permissions prevented pytest
from accessing its temporary directories; the checks passed through the approved
local execution path. No live services were accessed and no commits were made.
