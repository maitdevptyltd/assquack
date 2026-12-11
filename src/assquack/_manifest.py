from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from assquack._storage.tables import TableReference


@dataclass(frozen=True, slots=True)
class ExportRecord:
    export_id: str
    uri: str
    resolved_uri: str
    format: str
    row_count: int
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AssquackManifest:
    """Recorded state of the current publication, including its exported files."""

    database_path: Path
    table: TableReference
    run_id: str
    request_id: str
    asset_name: str
    operation_name: str
    last_updated_at: datetime
    published_row_count: int
    exports: tuple[ExportRecord, ...] = ()
