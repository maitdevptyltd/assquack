from __future__ import annotations

import hashlib
import inspect
import json
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from assquack._config import AssquackConfig
from assquack._errors import MissingAssetSchemaWarning
from assquack._options import AssetMode, ExportSpec, validate_options, validate_table
from assquack._storage.sql import sanitize_identifier
from assquack._storage.tables import TableReference
from assquack._templates import AssetTemplateFormatter


@dataclass(frozen=True, slots=True)
class AssquackRequest:
    """Fully resolved invocation inputs; argument values retain Python references."""

    fn: Callable[..., Any]
    arguments: tuple[Any, ...]
    keyword_arguments: Mapping[str, Any]
    config: AssquackConfig
    request_id: str
    asset_id: str
    asset_name: str
    operation_name: str
    definition_signature: str
    table: TableReference
    export: str | Mapping[str, str] | None
    mode: AssetMode
    use_cache: bool
    cache_expiration: timedelta | None

    def __post_init__(self) -> None:
        validate_options(self.table.table_name, self.mode, self.cache_expiration)


def resolve_request(
    *,
    fn: Callable[..., Any],
    arguments: tuple[Any, ...],
    keyword_arguments: Mapping[str, Any],
    table_template: str,
    name_template: str | None,
    export_template: str | ExportSpec | None,
    operation_name_template: str | None = None,
    mode: AssetMode,
    config: AssquackConfig,
    use_cache: bool,
    cache_expiration: timedelta | None,
) -> AssquackRequest:
    """Resolve names, exports and identity before producer execution."""
    validate_options(table_template, mode, cache_expiration)
    signature = inspect.signature(fn)
    bound = signature.bind(*arguments, **keyword_arguments)
    bound.apply_defaults()
    formatter = AssetTemplateFormatter(bound.args, bound)
    name = formatter.format(name_template or table_template)
    table_name = formatter.format(table_template)
    table = resolve_table(table_name, name)
    operation_name = (
        formatter.format(operation_name_template)
        if operation_name_template is not None
        else name
    )
    export = export_template
    if isinstance(export, str):
        export = formatter.format(export)
    elif export is not None:
        export = {"uri": formatter.format(export["uri"]), "format": export["format"]}
    asset_id = _identity_hash(
        {
            "name": name,
            "schema_name": table.schema_name.lower(),
            "table_name": table.table_name.lower(),
        }
    )
    request_id = _identity_hash(
        {
            "asset_id": asset_id,
            "function": f"{fn.__module__}.{fn.__qualname__}",
            "operation_name": operation_name,
            "mode": mode,
            "arguments": bound.arguments,
        }
    )
    return AssquackRequest(
        fn,
        arguments,
        keyword_arguments,
        config,
        request_id,
        asset_id,
        name,
        operation_name,
        str(signature),
        table,
        export,
        mode,
        use_cache,
        cache_expiration,
    )


def resolve_table(table_name: str, asset_name: str) -> TableReference:
    validate_table(table_name)
    if "." in table_name:
        schema, table = table_name.split(".", maxsplit=1)
    else:
        warnings.warn(
            f"Asset {asset_name!r} does not define a DuckDB schema; using 'main'. "
            "Set table='schema.table' to define one explicitly.",
            MissingAssetSchemaWarning,
            stacklevel=3,
        )
        schema, table = "main", table_name
    return TableReference(sanitize_identifier(schema), sanitize_identifier(table))


def _identity_hash(values: Mapping[str, object]) -> str:
    encoded = json.dumps(values, default=repr, sort_keys=True, separators=(",", ":"))
    return hashlib.md5(encoded.encode()).hexdigest()
