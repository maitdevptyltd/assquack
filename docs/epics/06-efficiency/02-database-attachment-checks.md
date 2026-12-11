# Database Attachment Checks

Status: **Complete**
Last updated: 2026-12-11
Epic: 06 Efficiency
Phase: 02
Related docs: [Storage Model](../../storage-model.md)

## Intent

An initialized store repeatedly checked attachment paths and shared engine
settings for every metadata read, stage update and nested storage operation.
A synthetic cache hit performed 15 attachment checks and 86 path resolutions.

## Implementation

Separate the existing lock and wait logging from attachment setup. A store
attaches and initializes its database when constructed, then uses the locked
connection for its operations. New stores, explicit `config.attach()` calls and
general queries still validate their requested configuration. The existing check
for a changed default connection remains in every locked operation.

This adds no attachment cache or lifecycle flags. Attachments already live for the
process lifetime; closing, replacing or detaching them while Assquack uses them
is unsupported. Changing configuration for a later call creates a new store and
runs the normal attachment checks.

## Validation

Measure a warm cached call before and after the change. Cover config conflicts,
multiple databases, native attachment spelling, default-connection replacement,
lock contention, exception release, async capture and publication. Run focused
and full offline tests, lint, formatting, type checking and documentation links.

## Related Docs

- [Epics](../README.md)
- [Storage Model](../../storage-model.md)
- [Configuration](../../configuration.md)

## Results

The same synthetic warm-cache call went from 15 attachment checks and 86
`Path.resolve()` calls to one attachment check and 17 path resolutions. The
independent reviewer reproduced both counts. This measures work removed, not a
claimed end-to-end timing improvement.

The corrected focused suite passed 76 tests, including offline export lifecycle
and failure checks. The full offline suite passed 588 tests; eight optional
pandas/Arrow cases were skipped because those packages are absent. Tests used
this checkout's `src` on `PYTHONPATH`, overriding the shared environment's editable
installation. Ruff lint/format, Pyright and `git diff --check` passed.

Independent review found no correctness or cleanliness issues and separately
passed 48 targeted tests after checking that the store keeps using its original
connection. Lock wait logging, exception release and default-connection identity
checks remain in place. Documentation validation reported only the nine existing
missing MAD.Prefect reference links, with no new broken links or terminology.
