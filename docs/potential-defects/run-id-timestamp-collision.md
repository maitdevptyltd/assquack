# Run ID collision from identical start timestamps

Status: **Reviewed; duplicate run IDs are rejected before capture**
Recorded: 2026-12-03
Reviewed baseline: `264b24f`

## Concern

Two executions of the same request with identical start timestamps calculate
the same run ID. Within the same database, the second fresh execution fails
when inserting its run record rather than proceeding as a distinct attempt.

## Evidence and limits

[AssquackRun.identify](../../src/assquack/_run.py) hashes the request ID and
the runtime timestamp with MD5. This is identical input producing an identical
ID, not a cryptographic hash collision.

[Existing run-identity tests](../../tests/test_run_identity.py) explicitly freeze
the clock and expect the second execution to raise a database constraint error.
They verify that the original run and fragment files are preserved and that the
second function call does not execute. These tests were read, not rerun for this
note. Occurrence under real scheduling has not been measured.

## Review outcome: 10 December 2026

The [fragment collision review](../reviews/2026-12-10-fragment-path-collisions.md)
traced the complete supported lifecycle. Within one database, duplicate IDs fail
before capture and the rejected attempt cannot run retention cleanup. The
identified cross-database shared-root scenario is addressed by database-specific
fragment namespaces. Run identity remains unchanged; do not treat this older
mocked-clock concern as evidence of a fragment-path collision.

## Related Docs

- [Potential defects](README.md)
- [Asset-model feedback](../reviews/2026-12-03-asset-model-feedback.md)
