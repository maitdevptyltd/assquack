# Asset, Request and Run Identity

Status: implemented refactor contract; validation tracked in the scope.
Last updated: 2026-12-10.

## The chain

```text
assets.asset_id <- requests.asset_id
requests.request_id <- runs.request_id
assets.asset_id <- runs.asset_id
```

Store asset name, schema name and table name on assets. Requests reference the
asset ID. Runs reference the request ID and also store asset_id for direct asset-specific diagnostic queries. This deliberate duplication was approved on 2026-12-10. Populate runs.asset_id from the request so they agree. Keep asset name and location columns solely on assets.

Approved on 2026-12-10: use MD5 for asset_id, request_id and run_id, storing each as a 32-character hexadecimal string in VARCHAR. These are deterministic identifiers, not security checks or randomly assigned GUIDs. Use consistent, deterministic input encoding.

## Asset ID

```python
asset_id = md5(canonical_encode(asset_name, schema_name, table_name))
```

Same identifying names produce the same asset ID within the selected database.
A changed asset name, schema or table produces a new asset ID. Configuration,
creation time and database file path do not contribute.

This replaces the earlier permanent UUID proposal. Renaming does not preserve
identity under this design. Existing uniqueness of schema/table remains an
agreed constraint: changing only the asset name at an occupied destination retains the existing AssetNameConflictError. Multiple definitions targeting that dataset share its asset name and distinguish their operations with operation_name.
Do not silently register two assets against one table. Asset names are also independently unique within the database. A copied dataset at a new table location needs a different asset name.

## Request ID

```python
request_id = md5(canonical_encode(
    asset_id,
    function_module_and_qualified_name,
    operation_name,
    materialization_mode,
    bound_arguments_including_defaults,
))
```

Replace the current asset-name, schema, table and database-path hash inputs with
asset_id. Retain the other existing identity inputs. Runtime config, including
retention and memory budget, does not independently change request identity.

The exact encoding above is illustrative. Preserve deterministic serialization
and explicitly test name normalization and argument encoding in implementation.
Current request encoding lowercases resolved schema/table names. The new asset
hash must use names consistent with metadata lookup and uniqueness rules.

## Run ID

Retain the current calculation:

```python
run_id = md5(f"{request_id}:{execution_start_timestamp.isoformat()}")
```

The actual code hashes encoded bytes and stores the hexadecimal digest. The
start timestamp is UTC and includes microseconds when present. A run records
one execution of a request; repeated requests normally produce distinct run IDs.

## Database and cache behaviour

The configured path selects the database. It is not part of asset, request or run
identity. `database_id` is a separate 32-character MD5 digest of the resolved
absolute database path, normalized with `os.path.normcase` as for attachment
identity. It isolates each database's fragments even when configured roots match.
An empty database has no metadata or cached publication, even if deterministic
IDs match IDs in a different database. IDs are not a global cross-database lookup.
Moving or copying an entire database carries its metadata and published tables.
A changed database path gives new captures a different database ID. Historical
cleanup still uses each run's saved absolute fragment directory.

Cache reuse requires caching to be enabled, a valid current publication for the
request and an unexpired cache policy. Retained staging and fragments are not
the cached dataset. A new asset identity produces a different request identity
and cannot reuse the old asset's publication as its cache entry.

## Copying a table for a new pipeline

Copy bronze.orders to sandbox.orders, then point a definition at sandbox.orders.
The different destination creates a new asset identity and new request identities.
Its run and publication history starts separately from bronze.orders. Copying the
table alone does not copy its Assquack publication record.

A future merge implementation can merge into the copied table and register the
first successful publication; no separate adoption operation is required for
that scenario. Append and merge are not implemented by this refactor decision.

## Fragment paths

```text
<root>/database_id=<database_id>/asset=<safe_asset_name>/request_id=<request_id>/run_id=<run_id>/
```

The existing asset_id=<request_id> directory label becomes request_id=<request_id>.
This correction does not replace the request ID component with an asset ID.

The database namespace and run primary key prevent the reviewed collision
scenario; see the [collision review](reviews/2026-12-10-fragment-path-collisions.md).

## Related Docs

- [Refactor scope](epics/05-asset-metadata/01-metadata-and-identity.md)
- [Storage model](storage-model.md)
- [Developer API](developer-api.md)
