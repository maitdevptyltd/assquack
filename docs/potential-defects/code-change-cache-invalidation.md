# Cached data after function code changes

Status: **Potential defect or policy gap; deferred**
Recorded: 2026-12-03
Reviewed baseline: `264b24f`

## Concern

A function's calculation can change while its module, qualified name, resolved
asset name and arguments remain the same. A valid cache can then return data
produced by the previous code instead of executing the revised calculation.

## Evidence and limits

[Request identity](../../src/assquack/_request.py) includes the function's module
and qualified name, not its implementation or a code version.
[Cache validation](../../src/assquack/_storage/cache.py) checks the current
publication's request identity, table availability and expiration. It does not
detect code changes. This behaviour is visible in code; no deployment scenario
was executed during this review. Whether automatic invalidation is required
remains a product decision, not a confirmed defect.

## Deferred follow-up

Decide whether explicit refresh after code changes is sufficient or whether an
explicit version or automatic invalidation mechanism is needed. Do not add
automatic code hashing as part of the current asset-model refactor.

## Related Docs

- [Potential defects](README.md)
- [Nested definition cache identity](nested-definition-cache-identity.md)
- [Asset-model feedback](../reviews/2026-12-03-asset-model-feedback.md)
