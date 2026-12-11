from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace

from assquack._exports.resolution import resolve_exports
from assquack._run import ACTIVE_RUNS, AssquackRun
from assquack._storage.cache import find_cached_run
from assquack._storage.records import RequestRecord
from assquack._storage.tables import TableReference
from assquack._store import AssquackStore


def resolve(
    run: AssquackRun,
    resources: ExitStack,
) -> None:
    """Populate the run with identifiers, metadata, cached publication and exports.

    The caller owns resource release and failure reporting. A cache hit retains the
    database lock in resources so its table cannot change before export finishes.
    """
    run.identify()
    run.store = AssquackStore(run.config)
    run.catalog = run.store.catalog
    run.request = replace(
        run.request, table=replace(run.request.table, catalog_name=run.catalog)
    )
    request = run.request
    run.log("Asset resolved; checking publication cache")
    with run.storage.connection() as connection:
        run.storage.register_asset(request)
        run.storage.save_request(
            RequestRecord(
                request.request_id,
                request.asset_id,
                request.operation_name,
                request.definition_signature,
                request.mode,
            )
        )
        run.storage.recover_interrupted_runs(
            request.table,
            tuple(
                active_id
                for catalog, active_id in ACTIVE_RUNS
                if catalog == run.catalog
            ),
        )
        if request.use_cache:
            run.cached = find_cached_run(
                connection,
                run.storage,
                request_id=request.request_id,
                table=request.table,
                expiration=request.cache_expiration,
            )
            if run.cached is None:
                run.log("Cache miss: materialization required")
        else:
            run.log("Cache disabled: materialization required")
        # Every call records its own diagnostics, including cache-hit exports.
        # Cached calls still point exports and results at the original publication.
        run.storage.start_run(run)
        run.persisted = True
        ACTIVE_RUNS.add((run.catalog, run.id))
        if run.cached is None:
            run.artifact.staging_table = TableReference(
                "assquack_stage", f"shaped_{run.id}", run.catalog
            )
        else:
            # Keep this table unchanged from cache selection through exports.
            # Cached calls do no awaited producer work while this lock is held.
            resources.enter_context(run.storage.connection())
            run.published_row_count = run.cached.published_row_count
            run.log(
                "Cache hit: skipping materialization; publication=%s rows=%d",
                run.cached.run_id,
                run.published_row_count,
            )
    outputs = resolve_exports(
        request.export,
        request.asset_name,
        run.config.export_destination if request.export is not None else None,
    )
    run.export_targets = resources.enter_context(outputs)
