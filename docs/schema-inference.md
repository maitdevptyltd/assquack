# Schema Inference

Each replacement infers its schema from the current run's completed NDJSON
fragments only. Prior published columns and types do not constrain the new table.

## Inference Flow

```mermaid
flowchart LR
  Rows[Normalized rows] --> Fragments[Completed NDJSON fragments]
  Fragments --> Strategy[Current-run schema strategy]
  Strategy --> Reader[DuckDB native inference]
  Reader --> Candidate[Typed candidate table]
  Candidate --> Current[Atomic table replacement]
```

DuckDB's native `read_json` scans all completed fragments with full sampling,
`union_by_name`, and nested inference. Late fields and differences between
fragments contribute to one run-level schema. Missing values within the run
become nulls under the inferred schema. Hive partition inference is disabled:
fragment directory labels never add columns or overwrite source fields such as
`asset` and `run_id`.

## Replacement Policy

`AssquackConfig(schema=SchemaConfig(replace="current_run"))` selects the implemented
policy. It is also the default. Use the existing per-call `assquack_config`
override to apply configuration to an individual asset. See
[Configuration](configuration.md#replacement-schema) for an example.

- New source fields appear in the next published table.
- `_qa_run_id` and `_qa_loaded_at` are reserved: publication generates them for
  the current run, including when the input is another materialized result.
- Fields absent from the entire current extraction disappear.
- Types are inferred afresh, including nested objects and arrays.
- An empty extraction publishes zero rows with only `_qa_run_id` and
  `_qa_loaded_at`; historical source columns are not retained.

Downstream queries expecting removed columns can fail. Continuation is future
work and is not an accepted configuration value. The framework owns an internal
registry with only `current_run` registered. Each strategy binds its own run
resources and implements `resolve()` without schema or context arguments. The
current-run strategy obtains completed fragments and performs inference itself;
the pipeline does not infer a schema before calling it. There is no public
registration or custom-strategy injection API.

## Schema Metadata

The published DuckDB table is the source of truth for its schema. Assquack no
longer creates or writes schema-history or observation tables. Obsolete history
readers and observation helpers are removed. Existing database tables and records
are not deleted by bootstrap; no compatibility shim or migration is introduced.

## Native Type Policy

DuckDB-inferred column types are retained, including heterogeneous `JSON`,
nested structures and lists. Assquack does not convert inferred `JSON` to
`VARIANT`. NDJSON fragments are local
ingestion evidence; the published DuckDB table remains canonical.

## Known Performance Concern

Schema discovery and staging currently repeat JSON inference. We have investigated
ways to reuse the discovered schema, but have not found a solution that preserves
supported behaviour and demonstrates the intended benefit. See the
[investigation record](potential-defects/repeated-json-schema-inference.md) before
revisiting this optimization.

## Related Docs

- [Materialization Lifecycle](materialization-lifecycle.md): candidate creation,
  atomic publication, and failure handling.
- [Storage Model](storage-model.md): fragment and metadata locations.
- [Configuration](configuration.md): schema policy and ingestion settings.
- [Approved MVP scope](journal/2026-09-08-mvp-scope.md): release decisions.
