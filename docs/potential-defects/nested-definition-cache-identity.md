# Nested definition cache identity

Status: **Potential defect; deferred**
Recorded: 2026-12-03
Reviewed baseline: `264b24f`

## Concern

Passing a bound definition as another definition's argument may produce a
different request ID after restarting Python, despite equivalent inputs. This
could cause an unnecessary cache miss and rerun.

## Evidence and limits

[Request identity serialization](../../src/assquack/_request.py) uses
`json.dumps(..., default=repr)`. The generated representation of
[AssquackDefinition](../../src/assquack/_definition.py) includes its function,
whose representation normally contains a process-specific memory address.
This is a code-review finding; the actual nested-definition cache scenario has
not been reproduced across processes. Frequency and impact are unmeasured.

## Deferred follow-up

Reproduce the same bound definition and outer request in two fresh Python
processes using synthetic inputs. If confirmed, consider a stable representation
of nested definitions' relevant function, settings and arguments. Keep this
outside the current refactor scope until separately taken up.

## Related Docs

- [Potential defects](README.md)
- [Asset-model feedback](../reviews/2026-12-03-asset-model-feedback.md)
