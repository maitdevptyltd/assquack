# Repeated JSON schema inference

Status: **Known inefficiency; no accepted solution yet**
Recorded: 2026-12-11
Reviewed baseline: `60cfe12399d7168aaab7ebd05ae14b2a321d4018`

## What happens today

After capture finishes, Assquack reads the fragment files to discover their
columns and types. When it creates the staging table, it opens another automatic
JSON reader, which discovers those columns and types again. Both readers use
`sample_size=-1`, so this repeats inference work over the extraction.

The relevant path is [AssquackStore.stage](../../src/assquack/_store.py),
[describe_fragments](../../src/assquack/_storage/schemas.py), and
[create_shaped_staging](../../src/assquack/_pipeline/stage.py).
This is a performance concern; it is not evidence that the current code returns
incorrect data. The current implementation remains in place.

## Investigation outcome

A doer and an independent reviewer investigated this on Windows with Python 3.13
and DuckDB 1.5.2, using synthetic data only. No clean solution was found that both
preserved supported behaviour and demonstrated the intended performance benefit.
The prototype was rejected and fully restored. No implementation fix was committed.

The approaches tested were:

- **Supply the discovered types to the second JSON reader.** This was faster on
  an ordinary-key fixture, but can lose values when source keys differ only by
  case. For example, DuckDB renames output columns for `ID` and `id`; using those
  output names as input keys does not preserve the original field mapping.
- **Reuse a DuckDB Python relation.** Initial probes appeared promising, but
  repeat tests with the actual reader options showed that projection and table
  creation repeated inference internally. Independent measurements on the
  250,000-row, approximately 46.7 MB fixture took about 0.47 seconds to bind,
  0.42 seconds to project and 1.20 seconds to create. Fewer Python reader calls
  did not establish less inference work. The earlier apparent reuse benefit
  was not reproduced and must not be treated as a validated optimization.
- **Create the staging table through the native relation API.** This also
  ignored the target catalog in a fully qualified name, placing staging tables
  in the default database. The full suite caught 11 failures. This route was
  rejected for correctness as well as the unproven performance benefit.
- **Use one query with dynamic column selection.** The tested expressions did
  not preserve the existing alphabetical column order, so they were not an
  equivalent replacement.

## Decision and future work

We are aware of the repeated inference and have not found an acceptable fix yet.
Keep the existing behaviour rather than introduce special-case fallbacks,
additional data copies or other machinery without a demonstrated benefit.
This is unresolved; it is not a claim that optimization is impossible.

Revisit when a concrete approach preserves source-key mapping, native nested
and JSON types, late and missing fields, column order, provenance replacement,
failed-cast-to-NULL behaviour, empty inputs, oversized-record recovery and
cross-database staging. Verify both equivalent output and reduced inference
work under the actual reader options. A benchmark on one ordinary schema or
counting Python method calls alone is insufficient.

## Related Docs

- [Schema inference](../schema-inference.md): current behaviour and type policy.
- [Materialization lifecycle](../materialization-lifecycle.md): staging and publication.
- [Potential defects](README.md): other tracked concerns and their status.
