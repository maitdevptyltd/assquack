from __future__ import annotations

import inspect

from assquack._collector import AssquackCollector
from assquack._run import AssquackRun


async def materialize(run: AssquackRun) -> None:
    """Call the producer and collect its returned or yielded incoming data."""
    collector = AssquackCollector(run.storage, run.request, run.id, run.artifact)
    try:
        # Producer code may await or call other definitions. No database lock spans it.
        run.log("Producer call started")
        value = run.request.fn(*run.request.arguments, **run.request.keyword_arguments)
        if inspect.isawaitable(value):
            value = await value
        run.log(
            "Producer returned; capturing output (lazy inputs execute during capture)"
        )
        await collector.collect(value)
        run.log(
            "Capture completed: rows=%d fragments=%d",
            run.incoming_row_count,
            len(run.artifact.fragments),
        )
    finally:
        collector.close()
