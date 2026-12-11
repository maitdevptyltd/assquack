# Native COPY File Discovery

Status: **Complete**
Last updated: 2026-12-11
Epic: 06 Efficiency
Phase: 01
Related docs: [Materialization Lifecycle](../../materialization-lifecycle.md)

## Intent

Avoid listing every earlier fragment whenever another native input chunk finishes.
Each COPY already knows which files it wrote; use that list instead.

## Scope and Architecture

Request `RETURN_FILES true` and fetch the COPY result while holding the existing
connection lock. Sort its returned paths before registering fragments. Keep the
existing bounded newline count for each file, empty-file removal, unique COPY
prefixes and failure evidence. No public API or dependency changes are needed.

## Validation

- Exercise real COPY with increasing chunk counts and count directory entries visited.
- Cover split output, relative/absolute paths, quotes, spaces and Unicode.
- Retain tests for mixed inputs, empty output, once-only execution, native JSON
  types, replacement-scan name conflicts and failed COPY evidence.
- Run focused tests, lint, formatting, type checking and the full offline suite.

DuckDB's [v1.5.0 COPY binder](https://github.com/duckdb/duckdb/blob/v1.5.0/src/planner/binder/statement/bind_copy.cpp#L167-L170)
recognizes `RETURN_FILES` as a generic COPY option and selects the changed-row
count plus file-list result. This is supported by the existing minimum version.
Runtime validation uses the installed DuckDB 1.5.2.

## Related Docs

- [Epics](../README.md)
- [Materialization Lifecycle](../../materialization-lifecycle.md)

## Results

On DuckDB 1.5.2, 25, 50 and 100 native chunks required zero directory glob
entries, versus 325, 1,275 and 5,050 entries for the former pattern. The independent
review also instrumented Python's underlying directory enumeration and confirmed
those counts against the previous writer and the updated writer.

The focused capture suite passed 22 tests; the full offline suite passed 585.
Eight optional pandas/Arrow tests were skipped because those packages are absent.
The tests ran with this checkout's `src` on `PYTHONPATH`, overriding the shared
environment's editable installation. Ruff lint/format and Pyright passed.
The documentation link check reported only nine existing references to missing
MAD.Prefect submodule files; this phase added no broken links.

Independent review found no correctness or cleanliness issue. It also checked
that COPY results are consumed under the connection lock and failed COPY files
remain available as evidence. No commit or push is part of this phase handoff.
