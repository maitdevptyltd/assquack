# Potential defects

Deferred concerns awaiting investigation or a product decision. Inclusion does
not establish a confirmed bug or authorise implementation. These items do not
block the asset-model refactor.

| Concern | Status |
| --- | --- |
| [Repeated JSON schema inference](repeated-json-schema-inference.md) | Known inefficiency; investigated, no accepted solution yet. |
| [Nested definition cache identity](nested-definition-cache-identity.md) | Deferred; verify across Python processes. |
| [Cached data after function code changes](code-change-cache-invalidation.md) | Deferred; decide intended invalidation behaviour. |
| [Run ID collision from identical start timestamps](run-id-timestamp-collision.md) | Reviewed; same-database duplicates rejected before capture; database fragment isolation implemented. |

## Related Docs

- [Documentation index](../README.md)
- [Asset-model feedback](../reviews/2026-12-03-asset-model-feedback.md)
