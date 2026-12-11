from __future__ import annotations

import logging
from decimal import Decimal
from math import ceil

from assquack._artifact import AssquackArtifact
from assquack._request import AssquackRequest
from assquack._storage.fragment_writer import (
    NDJSONFragmentWriter,
    fragment_run_directory,
    write_fragments,
)
from assquack._store import AssquackStore

_LOGGER = logging.getLogger(__name__)


class AssquackCollector:
    """Stream one run's incoming dataset through the established fragment writer."""

    def __init__(
        self,
        store: AssquackStore,
        request: AssquackRequest,
        run_id: str,
        artifact: AssquackArtifact,
    ) -> None:
        self.store = store
        self.artifact = artifact
        artifact.store = store
        artifact.run_id = run_id
        artifact.directory = fragment_run_directory(
            store.config.resolved_fragment_directory,
            request.asset_name,
            request.request_id,
            run_id,
        )
        self.writer = NDJSONFragmentWriter(
            artifact.directory,
            target_bytes=ceil(
                Decimal(str(store.config.ingestion.fragment_target_mb)) * 1_000_000
            ),
            run_id=run_id,
        )

    async def collect(self, value: object) -> AssquackArtifact:
        """Persist incrementally; retain file references, not consumed data."""
        self.artifact.row_count = await write_fragments(
            value, self.writer, self.store.config
        )
        self.artifact.fragments = self.writer.finish()
        self.artifact.complete = True
        self.artifact.data = None
        return self.artifact

    def close(self) -> None:
        try:
            self.writer.abort()
        except Exception:
            _LOGGER.warning(
                "Could not close fragments for run %s",
                self.artifact.run_id,
                exc_info=True,
            )
        finally:
            self.artifact.fragments = self.writer.fragments
