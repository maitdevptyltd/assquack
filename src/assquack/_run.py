from __future__ import annotations

import hashlib
import logging
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import perf_counter
from typing import TYPE_CHECKING, Literal, Required, TypedDict

from assquack._artifact import AssquackArtifact
from assquack._config import AssquackConfig
from assquack._manifest import AssquackManifest
from assquack._request import AssquackRequest
from assquack._store import AssquackStore

if TYPE_CHECKING:
    from assquack._exports.destinations import ExportDestination
    from assquack._exports.models import ExportTarget

StageName = Literal["resolve", "materialize", "stage", "publish", "export", "cleanup"]
StageStatus = Literal["unstarted", "running", "success", "failed", "skipped"]
STAGES: tuple[StageName, ...] = (
    "resolve",
    "materialize",
    "stage",
    "publish",
    "export",
    "cleanup",
)


class StageResult(TypedDict, total=False):
    status: Required[StageStatus]
    error_type: str
    error_message: str


def initial_pipeline_status() -> dict[StageName, StageResult]:
    return {name: {"status": "unstarted"} for name in STAGES}


_LOGGER = logging.getLogger(__name__)
# Access while holding the shared database lock, including recovery.
ACTIVE_RUNS: set[tuple[str, str]] = set()


@dataclass
class AssquackRun:
    """One execution's stage results, separate from its published dataset."""

    request: AssquackRequest
    runtime: datetime = field(default_factory=lambda: datetime.now(UTC))
    started: float = field(default_factory=perf_counter)
    run_id: str | None = None
    store: AssquackStore | None = None
    catalog: str | None = None
    persisted: bool = False
    cached: AssquackManifest | None = None
    artifact: AssquackArtifact = field(default_factory=AssquackArtifact)
    published_row_count: int | None = None
    export_targets: tuple[tuple[ExportDestination, ExportTarget], ...] = ()
    pipeline_status: dict[StageName, StageResult] = field(
        default_factory=initial_pipeline_status
    )

    @property
    def config(self) -> AssquackConfig:
        return self.request.config

    @property
    def storage(self) -> AssquackStore:
        assert self.store is not None
        return self.store

    @property
    def incoming_row_count(self) -> int | None:
        return self.artifact.row_count

    @property
    def id(self) -> str:
        assert self.run_id is not None
        return self.run_id

    @property
    def duration_ms(self) -> int:
        return int((perf_counter() - self.started) * 1000)

    @property
    def outcome(self) -> Literal["running", "success", "failed"]:
        statuses = [result["status"] for result in self.pipeline_status.values()]
        if "failed" in statuses:
            return "failed"
        return (
            "success"
            if all(s in ("success", "skipped") for s in statuses)
            else "running"
        )

    def identify(self) -> None:
        self.run_id = hashlib.md5(
            f"{self.request.request_id}:{self.runtime.isoformat()}".encode()
        ).hexdigest()

    def save_state(self) -> None:
        if self.persisted:
            with self.storage.connection():
                self.storage.save_run_state(self)

    def set_stage(self, name: StageName, status: StageStatus) -> None:
        self.pipeline_status[name] = {"status": status}
        self.save_state()

    def log(self, message: str, *args: object) -> None:
        _LOGGER.info(
            message + " [request=%s table=%s run=%s]",
            *args,
            self.request.request_id,
            self.request.table.sql,
            self.run_id or "unresolved",
        )

    @contextmanager
    def stage(self, name: StageName) -> Generator[None, None, None]:
        started = perf_counter()
        self.log("Stage %s started", name)
        try:
            self.set_stage(name, "running")
            yield
            # Publication records success inside its transaction, before commit.
            if self.pipeline_status[name]["status"] == "running":
                self.set_stage(name, "success")
        except BaseException as error:
            self.fail(name, error)
            raise
        self.log(
            "Stage %s completed in %d ms", name, int((perf_counter() - started) * 1000)
        )

    def fail(self, stage: StageName, error: BaseException) -> None:
        """Keep the original exception even if its diagnostic write also fails."""
        self.pipeline_status[stage] = {
            "status": "failed",
            "error_type": type(error).__name__,
            "error_message": str(error)[:4000],
        }
        error.add_note(
            f"Assquack {stage} failed for run {self.run_id or '(not yet identified)'}"
        )
        _LOGGER.error(
            "Stage %s failed [request=%s table=%s run=%s]",
            stage,
            self.request.request_id,
            self.request.table.sql,
            self.run_id,
            exc_info=True,
        )
        try:
            self.save_state()
        except Exception:
            _LOGGER.warning(
                "Could not record failure for run %s", self.run_id, exc_info=True
            )
