from __future__ import annotations

import importlib
import inspect
import json
import logging
import os
import re
from collections.abc import AsyncIterable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, cast
from uuid import uuid4

import duckdb

from assquack._asset import AssquackAsset
from assquack._config import AssquackConfig
from assquack._errors import MaterializationError
from assquack._storage.database import CONNECTION_LOCK, default_connection
from assquack._storage.sql import identifier_key, quote_identifier, quote_literal


@dataclass(frozen=True, slots=True)
class FragmentFile:
    index: int
    path: str
    row_count: int


_UNSAFE_PARTITION_VALUE = re.compile(r"[^A-Za-z0-9_.-]+")
_LOGGER = logging.getLogger(__name__)


def fragment_run_directory(
    root: Path, asset_name: str, request_id: str, run_id: str
) -> Path:
    """Build a local, Hive-style path for one asset materialization run."""

    safe_asset_name = _UNSAFE_PARTITION_VALUE.sub("_", asset_name).strip("_")
    if not safe_asset_name:
        safe_asset_name = "asset"

    return (
        root
        / f"asset={safe_asset_name}"
        / f"request_id={request_id}"
        / f"run_id={run_id}"
    )


class NDJSONFragmentWriter:
    """Write JSON-shaped rows into bounded, completed local fragments."""

    def __init__(
        self, directory: Path, *, target_bytes: int, run_id: str | None = None
    ) -> None:
        if target_bytes < 1:
            raise ValueError("Fragment target_bytes must be positive.")

        self._directory = directory
        self._target_bytes = target_bytes
        self._file: BinaryIO | None = None
        self._partial_path: Path | None = None
        self._rows_in_fragment = 0
        self._bytes_in_fragment = 0
        self._fragments: list[FragmentFile] = []
        self._finished = False
        self._copy_index = 0
        self._run_id = run_id

        # The database ID in this path gives each database its own fragment
        # directory, so matching run IDs in different databases do not share files.
        # Within one database, resolve() calls AssquackStore.start_run() before
        # creating this writer. That inserts the run into the runs table, which
        # rejects an existing run ID before any fragment writing starts.
        # We therefore deliberately allow an existing directory here instead of
        # adding another collision check. The investigation and decision are in:
        # docs/reviews/2026-12-10-fragment-path-collisions.md
        directory.mkdir(parents=True, exist_ok=True)

    @property
    def fragments(self) -> list[FragmentFile]:
        """Completed-file metadata, including files finished before capture failed."""
        return self._fragments.copy()

    def write_rows(self, rows: Mapping[str, Any] | Iterable[Mapping[str, Any]]) -> int:
        if self._finished:
            raise RuntimeError("Cannot write rows after fragments are complete.")

        records = (
            (cast(Mapping[str, Any], rows),) if isinstance(rows, Mapping) else rows
        )

        written = 0
        for row in records:
            try:
                encoded = json.dumps(
                    dict(row),
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            except (TypeError, ValueError) as error:
                raise MaterializationError(
                    "Asset rows must contain JSON-serializable values before "
                    "they can be written to local NDJSON fragments."
                ) from error

            # Count the exact bytes written, including the NDJSON record delimiter.
            record = (encoded + "\n").encode("utf-8")
            self._open_fragment()
            assert self._file is not None
            self._file.write(record)
            self._rows_in_fragment += 1
            self._bytes_in_fragment += len(record)
            written += 1

            if self._bytes_in_fragment >= self._target_bytes:
                self._complete_fragment()

        return written

    def write_relation(self, relation: duckdb.DuckDBPyRelation) -> int:
        """COPY native rows, then register only nonempty completed files."""
        if self._finished:
            raise RuntimeError("Cannot write rows after fragments are complete.")
        if self._file is not None:
            self._complete_fragment()

        # Each invocation has its own names, including empty or failed COPY output.
        prefix = f"copy_{self._copy_index:06d}_"
        self._copy_index += 1
        # COPY resolves a Python local directly. Pick a name absent from the
        # catalog because DuckDB gives SQL tables/views precedence over locals.
        # This inspects names only; the lazy input executes once, inside COPY.
        with CONNECTION_LOCK:
            connection = default_connection()
            occupied = {
                identifier_key(row[0])
                for row in connection.execute(
                    "SELECT table_name FROM duckdb_tables() "
                    "UNION SELECT view_name FROM duckdb_views()"
                ).fetchall()
            }
            alias = "assquack_capture_" + uuid4().hex
            while identifier_key(alias) in occupied:
                alias += "_"
            statement = (
                f"COPY {quote_identifier(alias)} "
                f"TO {quote_literal(str(self._directory))} "
                f"(FORMAT JSON, ARRAY false, FILE_SIZE_BYTES {self._target_bytes}, "
                "FILE_EXTENSION partial, OVERWRITE_OR_IGNORE true, RETURN_FILES true, "
                f"FILENAME_PATTERN {quote_literal(prefix + '{i}')})"
            )
            # A disposable Python frame supplies the generated local name to
            # DuckDB's replacement scan. SQL is a value, never Python code.
            bindings = {
                alias: relation,
                "connection": connection,
                "statement": statement,
            }
            try:
                result = eval("connection.execute(statement).fetchone()", {}, bindings)
            except duckdb.InvalidInputException as error:
                if "another Connection" in str(error):
                    raise MaterializationError(
                        "DuckDB relation inputs must belong to "
                        "duckdb.default_connection(). "
                        "Create them with duckdb.sql/query or an Assquack query. "
                        "Relations from independent connections are unsupported."
                    ) from error
                raise
            finally:
                bindings.clear()

        # COPY returns the paths it wrote. Listing the directory here would visit
        # every earlier fragment again for each new chunk. Fetching that result
        # inside the lock also protects it from another connection.execute call.
        written = 0
        for partial_path in sorted(Path(filename) for filename in result[1]):
            # JSON COPY has no per-file RETURN_STATS. Count delimiters in bounded
            # buffers; escaped newlines inside records do not contain a literal LF.
            with partial_path.open("rb") as source:
                row_count = sum(
                    block.count(b"\n")
                    for block in iter(lambda: source.read(1024 * 1024), b"")
                )
            if row_count == 0:
                partial_path.unlink()
                continue
            self._register_fragment(partial_path, row_count)
            written += row_count
        return written

    def finish(self) -> list[FragmentFile]:
        if not self._finished:
            if self._file is not None:
                self._complete_fragment()

            marker = self._directory / "_COMPLETE"
            marker.touch(exist_ok=False)
            self._finished = True

        return list(self._fragments)

    def abort(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def _open_fragment(self) -> None:
        if self._file is not None:
            return

        index = len(self._fragments)
        self._partial_path = self._directory / f"fragment={index:06d}.partial"
        self._file = self._partial_path.open("xb")
        self._rows_in_fragment = 0
        self._bytes_in_fragment = 0

    def _complete_fragment(self) -> None:
        assert self._file is not None
        assert self._partial_path is not None

        self._file.flush()
        os.fsync(self._file.fileno())
        self._file.close()

        self._register_fragment(self._partial_path, self._rows_in_fragment)

        self._file = None
        self._partial_path = None
        self._rows_in_fragment = 0
        self._bytes_in_fragment = 0

    def _register_fragment(self, partial_path: Path, row_count: int) -> None:
        index = len(self._fragments)
        completed_path = self._directory / f"fragment={index:06d}.ndjson"
        partial_path.replace(completed_path)
        self._fragments.append(
            FragmentFile(index=index, path=str(completed_path), row_count=row_count)
        )
        _LOGGER.debug(
            "Fragment completed: index=%d rows=%d [run=%s]",
            index,
            row_count,
            self._run_id,
        )


async def write_fragments(
    value: object, writer: NDJSONFragmentWriter, config: AssquackConfig
) -> int:
    """Dispatch each yielded value before considering generic iteration."""
    # Import here because asset execution itself imports the capture pipeline.
    from assquack._artifact import AssquackArtifact
    from assquack._definition import AssquackDefinition
    from assquack._result import AssquackResult

    if value is None:
        return 0
    if isinstance(value, Mapping):
        return writer.write_rows(cast(Mapping[str, Any], value))
    if isinstance(value, AssquackDefinition):
        value = await value(assquack_config=config)
    if isinstance(value, AssquackResult):
        value = value.asset
    if isinstance(value, AssquackArtifact):
        if value.complete or value.cached:
            relation = await value.query()
            return writer.write_relation(relation) if relation is not None else 0
        data, value.data = value.data, None
        return await write_fragments(data, writer, config)
    if isinstance(value, AssquackAsset):
        return writer.write_relation(await value.query())
    if isinstance(value, duckdb.DuckDBPyRelation):
        return writer.write_relation(value)

    # Optional native libraries are imported only for their own objects, keeping
    # ordinary Python capture independent of pandas and Arrow installations.
    modules = {base.__module__.split(".")[0] for base in type(value).__mro__}
    if "pandas" in modules or "pyarrow" in modules:
        with CONNECTION_LOCK:
            connection = default_connection()
            if "pandas" in modules:
                pd = importlib.import_module("pandas")

                if isinstance(value, pd.DataFrame):
                    if cast(Any, value).empty:
                        return 0
                    return writer.write_relation(cast(Any, connection).from_df(value))
            if "pyarrow" in modules:
                pa = importlib.import_module("pyarrow")

                if isinstance(value, (pa.Table, pa.RecordBatch)):
                    if cast(Any, value).num_rows == 0:
                        return 0
                    return writer.write_relation(connection.from_arrow(value))

    written = 0
    if isinstance(value, AsyncIterable):
        iterator = aiter(cast(AsyncIterable[object], value))
        try:
            async for item in iterator:
                written += await write_fragments(item, writer, config)
        except BaseException as error:
            await _close_failed_generator(iterator, error)
            raise
        return written
    if isinstance(value, Iterable) and not isinstance(value, (str, bytes, bytearray)):
        iterator = iter(cast(Iterable[object], value))
        try:
            for item in iterator:
                written += await write_fragments(item, writer, config)
        except BaseException as error:
            await _close_failed_generator(iterator, error)
            raise
        return written
    raise MaterializationError(
        "Assets must return or yield mappings, pandas DataFrames, Arrow tables or "
        "record batches, DuckDB relations, Assquack definitions/assets/artifacts, "
        "or iterables "
        "of these values. Decode HTTP responses before returning their JSON data."
    )


async def _close_failed_generator(iterator: object, error: BaseException) -> None:
    # Generator scopes must unwind in the consuming task, before its asset context
    # exits. Later garbage collection may run in a different ContextVar context.
    try:
        if inspect.isasyncgen(iterator):
            await iterator.aclose()
        elif inspect.isgenerator(iterator):
            iterator.close()
    except BaseException as cleanup_error:
        error.add_note(f"Generator cleanup also failed: {cleanup_error}")
