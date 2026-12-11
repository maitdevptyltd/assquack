from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import urlsplit

from assquack._errors import ExportError
from assquack._exports.models import ExportTarget

_FORMAT_OPTIONS: dict[str, dict[str, object]] = {
    "parquet": {},
    "csv": {"header": True},
    "json": {"array": False},
}
EXPORT_FORMATS = frozenset(_FORMAT_OPTIONS)


def parse_export_targets(
    export: str | Mapping[str, str],
    *,
    asset_name: str,
    base_uri: str,
) -> tuple[ExportTarget, ...]:
    """Expand one declaration, retaining its first format as the default output."""
    explicit_format = None
    if isinstance(export, Mapping):
        alias = export.get("uri")
        explicit_format = export.get("format")
        if alias is None:
            raise ExportError("Structured export targets require a 'uri'.")
        if explicit_format is not None and explicit_format not in EXPORT_FORMATS:
            raise ExportError("Unsupported export format.")
    else:
        alias = export

    parts = alias.split("|")
    if any(not part or part != part.strip() for part in parts):
        raise ExportError("Export aliases require nonempty paths and format entries.")
    first, *additional = parts
    if any(part not in EXPORT_FORMATS for part in additional):
        raise ExportError("Pipe entries must be format names, not additional paths.")
    if explicit_format is not None and additional:
        raise ExportError("An explicit format cannot be combined with pipe syntax.")

    if first.startswith("assquack://"):
        suffix = PurePosixPath(first.removeprefix("assquack://")).suffix.lower()
    elif "://" in first:
        parsed = urlsplit(first)
        if parsed.query or parsed.fragment:
            raise ExportError("Export URIs cannot contain query strings or fragments.")
        suffix = PurePosixPath(parsed.path).suffix.lower()
    else:
        suffix = PurePosixPath(first).suffix.lower()

    if first in EXPORT_FORMATS:
        selected_format = first
        stem = asset_name
    elif suffix:
        selected_format = suffix[1:]
        if selected_format not in EXPORT_FORMATS:
            raise ExportError(f"Unsupported export suffix: {suffix!r}.")
        stem = first[: -len(suffix)]
    else:
        selected_format = explicit_format or "parquet"
        stem = first
    if explicit_format is not None and explicit_format != selected_format:
        raise ExportError("Explicit export format conflicts with the alias or suffix.")

    formats = [selected_format, *additional]
    if len(set(formats)) != len(formats):
        raise ExportError("An export declaration cannot repeat a format.")

    targets: list[ExportTarget] = []
    for format_name in formats:
        uri = f"{stem}.{format_name}"
        options = _FORMAT_OPTIONS[format_name].copy()
        if uri.startswith("assquack://"):
            relative_path = uri.removeprefix("assquack://").lstrip("/")
        elif (
            "://" in uri
            or PurePosixPath(uri).is_absolute()
            or PureWindowsPath(uri).is_absolute()
        ):
            targets.append(ExportTarget(alias, uri, uri, format_name, options))
            continue
        else:
            relative_path = uri

        resolved = (
            f"{base_uri.rstrip('/')}/{relative_path}"
            if "://" in base_uri
            else str(Path(base_uri) / Path(relative_path))
        )
        targets.append(
            ExportTarget(
                alias, f"assquack://{relative_path}", resolved, format_name, options
            )
        )
    return tuple(targets)
