from __future__ import annotations

from assquack._exports.operations import write_exports
from assquack._run import AssquackRun


def export(run: AssquackRun) -> None:
    """Write requested exports and record each file that completes successfully."""
    assert run.published_row_count is not None
    with run.storage.connection() as connection:
        write_exports(
            connection,
            run.storage,
            run.request.table,
            run.export_targets,
            request_id=run.request.request_id,
            run_id=run.cached.run_id if run.cached else run.id,
            row_count=run.published_row_count,
            skip_completed=run.cached is not None,
        )
