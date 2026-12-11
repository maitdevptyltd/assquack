# Assquack Documentation

Assquack is a standalone DuckDB-native data asset library. These documents split
the architecture into focused zones so each topic has one owner.

## Architecture

- [Asset concepts](asset-concepts.md): definitions, requests, incoming artifacts and maintained datasets.

- [Overview](overview.md): what Assquack is, what it is not, and the design
  philosophy.
- [Developer API](developer-api.md): the public Python contract for assets,
  queries, caching, arguments, and accepted inputs.
- [Programmatic Patterns](programmatic-patterns.md): concrete instances of
  commands, strategies, repositories, adapters, and other patterns in the code.
- [Materialization Lifecycle](materialization-lifecycle.md): what happens when
  an asset runs.
- [Schema Inference](schema-inference.md): current-run deep inference for
  inconsistent API payloads.
- [Storage Model](storage-model.md): DuckDB files, system tables, staging
  tables, locks, and future shared storage.
- [Exports](exports.md): export aliases, file types, ADLS/ABFSS, and
  compatibility artifacts.
- [Configuration](configuration.md): environment variables, Pydantic config,
  optional Hydra adaptation, and DuckDB settings.
- [MAD.Prefect Reference](mad-prefect-reference.md): historical/migration
  reference only. Assquack core does not depend on Prefect.
- [Roadmap](roadmap.md): MVP phases, acceptance criteria, open decisions, and
  later exploration.
- [Epics](epics/README.md): operational phase tracking for implementation
  work.
- [Native COPY File Discovery](epics/06-efficiency/01-native-copy-files.md):
  implementation and validation of native capture file discovery.

- [Database Attachment Checks](epics/06-efficiency/02-database-attachment-checks.md):
  implementation and validation of initialized-store connection reuse.

## Knowledge Map

```mermaid
flowchart LR
  Overview[Overview] --> DeveloperAPI[Developer API]
  DeveloperAPI --> DeveloperExamples[Developer Examples]
  DeveloperAPI --> Materialization[Materialization Lifecycle]
  Materialization --> SchemaInference[Schema Inference]
  Materialization --> StorageModel[Storage Model]
  Materialization --> Exports[Exports]
  SchemaInference --> StorageModel
  StorageModel --> Configuration[Configuration]
  Exports --> Configuration
  Overview --> MADPrefect[MAD.Prefect Reference]
  MADPrefect --> DeveloperAPI
  Roadmap[Roadmap] --> DeveloperAPI
  Roadmap --> Materialization
  Roadmap --> SchemaInference
  Roadmap --> StorageModel
  Roadmap --> Exports
  Roadmap --> Epics[Epics]
```

Use the map as a reading path: start with [Overview](overview.md), then follow
the topic links that match the work in front of you.

## Examples

- [Materialization walkthrough](materialization-walkthrough.md): a Prefect/Kubernetes
  integration from global asset definitions through `MaterializationRequest`,
  NDJSON capture, DuckDB publication and Azure exports.
- [Developer Examples](developer-examples.md): concise usage examples for the
  required table-first API.

## Historical Pointer

- [Original MVP Plan Archive](assquack-mvp-plan.md): retained as the original
  monolithic planning note for history.

## Research

- [NDJSON writing and fragment sizing diagnostics](research/2026-10-28-ndjson-diagnostics.md):
  synthetic writer/sizing comparisons, full inference timing, reproducible trials,
  and limitations; no production normalization decision.

## Implementation Tracking

- [Repeated JSON schema inference](potential-defects/repeated-json-schema-inference.md):
  known inefficiency, rejected approaches and requirements for a future fix.

- [Fragment path collision review](reviews/2026-12-10-fragment-path-collisions.md):
  investigation, database isolation and evidence required to reopen the finding.

- [Potential defects](potential-defects/README.md): deferred concerns awaiting
  investigation or a product decision, separate from committed implementation scope.

- [Asset model branch feedback](reviews/2026-12-03-asset-model-feedback.md): author's
  functional review decisions for `refactor/asset-model` against its parent.

- [Asset model refactor scope](epics/04-asset-model/01-object-boundaries.md): implemented contracts for results, asset/operation names, identity, caching and retention; includes both refactor passes and validation.

- [Destination table fragment retention](epics/03-fragment-retention/01-table-scoped-retention.md): proposed retention across identities, configurable success/failure counts and cleanup safeguards.

- [MVP simplification decisions](reviews/2026-11-09-mvp-scope-options.md):
  completed reductions, retained features and the stage-tracking discussion for Maitland.

- [Request snapshots and run stages](epics/01-mvp/08-request-and-run-pipeline.md):
  implementation and validation of the five-stage pipeline and request guarantees.

- [Architecture and run flow proposal — 6 November 2026](reviews/2026-11-06-architecture-and-run-flow.md):
  implemented architecture decisions and later amendments, with the original
  proposal retained as historical context.
- [Repository review — 4 November 2026](reviews/2026-11-04-repository-review.md):
  readability-first review, adjudicated correctness findings, minimal remedies,
  and repository coverage.
- [Design review remit](reviews/design-review-remit.md): review assignment for API
  consistency, responsibility boundaries, simplicity and requirement preservation;
  findings first, without implementation changes.
- [Default connection and direct fragment writing](epics/01-mvp/07-default-connection.md):
  named database attachments on the shared DuckDB default connection, native
  query results, direct fragment capture and validation evidence.
- [MVP extensibility defects](epics/01-mvp/06-extensibility-defects.md): numbered
  source-review findings, proposed acceptance criteria and related release gaps
  to work through individually before commissioning implementation.
- [Epics](epics/README.md): phase files with status headers, checklists, and
  validation notes.
- [8 September 2026 MVP scope journal](journal/2026-09-08-mvp-scope.md): huddle
  suggestions, Rowan's responses, the 21 October first-release scope, and later
  amendments including the 26 October schema/mode and normalization review and
  the 27 October DuckDB-only export scope decision.

- [Asset metadata refactor scope](epics/05-asset-metadata/01-metadata-and-identity.md): approved asset schema, request identity decisions and remaining table review.

- [Asset, request and run identity](asset-identity.md): proposed derivation rules and metadata relationships for the asset metadata refactor.
