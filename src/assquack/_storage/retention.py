from __future__ import annotations

import re
import stat
from collections.abc import Iterable
from pathlib import Path

from assquack._config import RetentionPolicy
from assquack._storage.fragment_writer import fragment_run_directory
from assquack._storage.tables import TableReference
from assquack._store import AssquackStore

_RUN_ID = re.compile(r"[0-9a-f]{32}")
_FRAGMENT_FILE = re.compile(
    r"(?:_COMPLETE|fragment=\d{6,}\.(?:ndjson|partial)|"
    r"copy_\d{6,}_\d+\.partial)"
)


def prune_fragments(
    metadata: AssquackStore,
    table: TableReference,
    config: RetentionPolicy,
    current_run_id: str | None = None,
) -> None:
    for run in metadata.find_obsolete_fragment_runs(
        table,
        config.successful_fragment_runs,
        config.failed_fragment_runs,
        current_run_id,
    ):
        _remove_run_directory(run.root, run.asset_name, run.request_id, run.run_id)


def prune_staging(
    metadata: AssquackStore,
    table: TableReference,
    config: RetentionPolicy,
    current_run_id: str | None = None,
) -> None:
    metadata.prune_staging(
        table,
        config.successful_staging_runs,
        config.failed_staging_runs,
        current_run_id,
    )


def _reject_redirected_path(path: Path) -> None:
    # lstat checks the original spelling: resolve() alone would conceal links.
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Refusing redirected fragment path: {part}")


def existing_fragment_directories(directories: Iterable[Path]) -> set[Path]:
    """List eligible request folders without probing every historical run path."""
    requests = {directory.parent for directory in directories}
    existing: set[Path] = set()
    for asset in {request.parent for request in requests}:
        try:
            _reject_redirected_path(asset)
        except FileNotFoundError:
            continue
        for request in asset.iterdir():
            if request not in requests:
                continue
            # Only visit locations belonging to eligible catalog runs. Unknown
            # requests and active-only requests must remain untouched.
            _reject_redirected_path(request)
            existing.update(request.iterdir())
    return existing


def _remove_run_directory(
    root: Path, asset_name: str, request_id: str, run_id: str
) -> None:
    if re.fullmatch(r"[0-9a-f]{32}", request_id) is None:
        raise ValueError(f"Unsafe fragment request identifier: {request_id!r}")
    if _RUN_ID.fullmatch(run_id) is None:
        raise ValueError(f"Unsafe fragment run identifier: {run_id!r}")
    if ".." in root.parts:
        raise ValueError(f"Unsafe fragment root: {root}")

    root = root.absolute()
    directory = fragment_run_directory(root, asset_name, request_id, run_id)
    try:
        _reject_redirected_path(directory)
    except FileNotFoundError:
        return
    if directory.resolve().parents[2] != root.resolve():
        raise ValueError(f"Fragment directory escapes configured root: {directory}")

    # Capture produces only flat files. Unknown content is retained for inspection;
    # never recurse into directories supplied by another process or application.
    files = list(directory.iterdir())
    for path in files:
        _reject_redirected_path(path)
        if not stat.S_ISREG(path.lstat().st_mode) or not _FRAGMENT_FILE.fullmatch(
            path.name
        ):
            raise ValueError(f"Unexpected content in fragment directory: {path}")
    for path in files:
        _reject_redirected_path(path)
        path.unlink()
    _reject_redirected_path(directory)
    directory.rmdir()
