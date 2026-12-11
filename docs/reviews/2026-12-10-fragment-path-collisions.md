# Fragment Path Collision Review

Status: **Implemented and validated offline**
Reviewed: 2026-12-10
Baseline: `96de148a9b1790e7ccf7c9e09f0ee36df94a8020`
Finding: [PR 2 fragment retention](https://github.com/RFARQ3/assquack/pull/2#discussion_r4866436963)

## Decision

Isolate each database's fragments using a deterministic, 32-character MD5
`database_id` derived from its normalized absolute database file path. Keep
asset, request and run identities unchanged. The resulting layout is:

```text
<configured-root>/database_id=<id>/asset=<name>/request_id=<id>/run_id=<id>/
```

`AssquackConfig.resolved_fragment_directory` adds the database namespace.
The collector uses that effective root and run configuration saves its absolute
path. Retention reads the saved root directly, so changes to current settings
cannot redirect historical cleanup. No new metadata fields or ownership flags
are needed. Moving the database changes the ID for new captures.

Database isolation removes the cross-database collision identified below.
Within one database, the run primary key already rejects duplicate IDs before
capture. We therefore removed exclusive run-directory creation and use
`mkdir(parents=True, exist_ok=True)`. This is a deliberate design decision,
not an omitted collision guard. Existing filesystem checks in retention remain.

## Investigation

An extensive review traced identity inputs and timestamp precision, database
attachment and primary keys, capture ordering, writer lifetimes, fragment and
COPY naming, retries, cache hits, interrupted-run recovery and retention.
An independent investigator's findings were checked against the same PR head.

Within one database, `start_run` inserts the run before collector creation.
A duplicate run ID fails the primary-key check; `persisted` remains false,
so the rejected attempt cannot perform fragment retention cleanup. The
reviewer's conditional description of directory creation failing followed by
cleanup did not establish that this same-database path was reachable.

The only realistic fragment-path collision identified by this review was
separate databases sharing a fragment root. For example, two Windows workers
build `current.duckdb` and `candidate.duckdb` from the same function and arguments,
with both files in one directory. Both default to the same `fragments` root.
Database placement is absent from request identity. On Windows Python 3.11/3.12,
ordinary clock reads can match within a coarse system-clock tick, producing
matching run IDs. Each independent database accepts its run row. The first
worker creates the shared directory; the second encounters it, then its failed
run can cause retention to select that directory. This requires neither frozen
time nor operator manipulation. Database namespaces remove the shared path.

Other candidates did not establish a realistic fragment-path collision:

- Retries and restarts create fresh runs. Recovery updates diagnostics rather
  than replaying capture with an old run ID.
- Cache hits do not create fragment writers.
- Async overlap alone is insufficient: resolve and collector construction
  precede the producer's first await.
- Chunks use one writer with increasing fragment and COPY indices.
- Equal sanitized asset names do not equate request and run IDs.
- Orphaned files do not explain how a new invocation obtains their exact path.
- Frozen clocks, manually seeded folders and fabricated hash collisions are
  not evidence of realistic occurrence.

## Evidence and validation

The investigator used unmodified Windows CPython 3.11.9: 1,000 ordinary
`datetime.now(UTC).isoformat()` reads returned one distinct value.
`time.get_clock_info("time")` reported `GetSystemTimeAsFileTime()` and
0.015625-second resolution. Python documents the precision improvement in
[Python 3.13](https://docs.python.org/3.13/whatsnew/3.13.html).

That was a real-clock probe, not an end-to-end reproduction of the old pipeline.
The Python 3.11 environment lacked the dependencies for that reproduction.
The old mocked-clock/pre-created-directory test only demonstrated conditional
behavior and has been replaced with database-isolation regression coverage.

Deterministic regression tests deliberately give separate databases matching
request IDs and run IDs. They verify successful captures and failed-capture
cleanup preserve the other database's fragments. This validates isolation;
it does not claim to reproduce real-clock timing. Existing duplicate-run tests
verify that one database rejects duplicate IDs before source execution and
preserves prior metadata and files. Root-change and working-directory-change
tests verify retention continues using each run's recorded directory.

Validated on 2026-12-10 using the existing Python 3.13 Assquack environment:

- Full offline suite: 571 passed, 8 skipped (optional pandas/pyarrow absent).
- Scoped Ruff lint and format checks passed.
- Scoped Pyright: 0 errors, 0 warnings.
- Independent reviewer: 11 selected tests passed; correctness and simplicity approved.
- Git whitespace check passed.
- Markdown link check reported only nine pre-existing historical references to
  the uninitialized MAD.Prefect submodule; no new missing targets.

No customer systems or data were used. The implementation remains in the working
tree; no implementation commit or push has been made.

## Subsequent reviews

Read this record before reopening the fragment-collision finding. A new finding
must provide a concrete reproduction through supported execution that defeats
the database namespace or same-database registration protection. Merely pointing
to an exception and a `finally` block is insufficient. Do not restore ownership
metadata or collision-specific cleanup machinery for this reviewed scenario.

The conclusion concerns the execution paths reviewed here. It does not claim
that clock measurements or finite tests prove every imaginable scenario
impossible. New evidence remains reviewable; repeating unsupported hypotheticals
is not a new finding.

## Related Docs

- [Identity](../asset-identity.md): database, asset, request and run identities.
- [Lifecycle](../materialization-lifecycle.md): registration before capture.
- [Storage model](../storage-model.md): fragment layout and retention.
- [Configuration](../configuration.md): configured and resolved fragment roots.
- [Earlier timestamp concern](../potential-defects/run-id-timestamp-collision.md):
  historical same-database discussion and mocked-test limits.
