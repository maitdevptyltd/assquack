"""Resolve, materialize, stage, publish, export and clean up one asset call."""

from __future__ import annotations

from contextlib import ExitStack

from assquack._artifact import AssquackArtifact
from assquack._asset import AssquackAsset
from assquack._pipeline.export import export
from assquack._pipeline.materialize import materialize
from assquack._pipeline.publish import publish
from assquack._pipeline.resolve import resolve
from assquack._pipeline.stage import stage
from assquack._request import AssquackRequest
from assquack._result import AssquackResult
from assquack._run import ACTIVE_RUNS, AssquackRun
from assquack._storage.database import CONNECTION_LOCK


async def run_pipeline(request: AssquackRequest) -> AssquackResult:
    """Record each stage, preserving committed data if a later step fails."""
    run = AssquackRun(request)
    resources = ExitStack()
    failure: BaseException | None = None
    try:
        # Stage 1: Resolve
        # Resolve the request, register the run and check for cached data.
        # Prepare exports now so missing configuration fails before source work.
        with run.stage("resolve"):
            resolve(run, resources)

        # Stage 2: Materialize
        # Run the source and write its incoming data to fragment files.
        # Cached data lets us skip stages 2, 3 and 4.
        if run.cached is None:
            with run.stage("materialize"):
                await materialize(run)
        else:
            for name in ("materialize", "stage", "publish"):
                # Saving "skipped" can fail even though no source work is needed.
                # Record that error so cleanup cannot leave the call looking successful.
                try:
                    run.set_stage(name, "skipped")
                except BaseException as error:
                    run.fail(name, error)
                    raise

        # No database lock spans producer awaits. Hold it through publication
        # and export so another call cannot replace the data being exported.
        with run.storage.connection():
            if run.cached is None:
                # Stage 3: Stage
                # Load the fragments into a staging table and shape the columns.
                with run.stage("stage"):
                    stage(run)
                # Stage 4: Publish
                # Replace the published table and save its publication details
                # together, so both changes succeed or both are rolled back.
                with run.stage("publish"), run.storage.transaction():
                    publish(run)
                    run.set_stage("publish", "success")
                run.log("Publication committed: rows=%d", run.published_row_count)

            # Stage 5: Export
            # Export the published data to the configured destination.
            # Skip this stage when no exports were requested.
            with run.stage("export"):
                if run.export_targets:
                    export(run)
                else:
                    run.set_stage("export", "skipped")
                    run.log("Export skipped: no outputs configured")

            manifest = run.storage.manifest(run.request.table)
            assert manifest is not None
            result = AssquackResult(
                asset=AssquackAsset(
                    run.storage, run.request.table, manifest.asset_name
                ),
                manifest=manifest,
                incoming_artifact=run.artifact
                if run.cached is None
                else AssquackArtifact(cached=True),
            )
    except BaseException as error:
        failure = error
        raise
    finally:
        # Stage 6: Cleanup
        # Remove old fragments and staging tables according to retention
        # settings, then release resources. This runs even if an earlier stage fails.
        # A cleanup failure also fails the call. If an earlier error already exists,
        # keep it as the main error and record the cleanup failure alongside it.
        try:
            for name, outcome in run.pipeline_status.items():
                if name != "cleanup" and outcome["status"] == "unstarted":
                    outcome["status"] = "skipped"
            with run.stage("cleanup"):
                cleanup(run)
                resources.close()
        except BaseException as cleanup_error:
            # Entering the stage writes diagnostics and can fail before cleanup
            # starts. Release resources even then, keeping the first error.
            try:
                resources.close()
            except BaseException as release_error:
                cleanup_error.add_note(f"Resource release also failed: {release_error}")
            if failure is None:
                raise
            failure.add_note(
                f"Cleanup also failed: {type(cleanup_error).__name__}: {cleanup_error}"
            )
        finally:
            if run.persisted and run.catalog is not None:
                with CONNECTION_LOCK:
                    ACTIVE_RUNS.discard((run.catalog, run.id))

    run.log(
        "Run completed in %d ms: cached=%s rows=%d publication=%s",
        run.duration_ms,
        run.cached is not None,
        run.published_row_count,
        manifest.run_id,
    )
    return result


def cleanup(run: AssquackRun) -> None:
    if run.store is not None and run.persisted:
        run.storage.cleanup(run.request.table, run.id)
