"""Public import surface for Assquack."""

import os as _os

from assquack._artifact import AssquackArtifact
from assquack._asset import AssquackAsset
from assquack._collector import AssquackCollector
from assquack._config import (
    AssquackConfig,
    DuckDBConfig,
    IngestionConfig,
    RetentionPolicy,
    SchemaConfig,
)
from assquack._decorator import asset
from assquack._definition import AssquackDefinition
from assquack._errors import (
    ArtifactExpiredError,
    AssetNameConflictError,
    MissingAssetSchemaWarning,
)
from assquack._exports.destinations import ExportDestination, FileSystemDestination
from assquack._manifest import AssquackManifest, ExportRecord
from assquack._options import AssetMode, ExportFormat, ExportSpec
from assquack._request import AssquackRequest
from assquack._result import AssquackResult
from assquack._run import AssquackRun
from assquack._store import AssquackStore

__all__ = [
    "ArtifactExpiredError",
    "AssetMode",
    "AssetNameConflictError",
    "AssquackArtifact",
    "AssquackAsset",
    "AssquackCollector",
    "AssquackConfig",
    "AssquackDefinition",
    "AssquackManifest",
    "AssquackRequest",
    "AssquackResult",
    "AssquackRun",
    "AssquackStore",
    "DuckDBConfig",
    "ExportDestination",
    "ExportFormat",
    "ExportRecord",
    "ExportSpec",
    "FileSystemDestination",
    "IngestionConfig",
    "MissingAssetSchemaWarning",
    "RetentionPolicy",
    "SchemaConfig",
    "asset",
]

# Placement settings opt into import-time initialization. Resource and export
# settings alone do not request a disk database. No .env file is loaded.
if any(name in _os.environ for name in ("ASSQUACK_HOME", "ASSQUACK_DATABASE_PATH")):
    AssquackConfig().attach()
