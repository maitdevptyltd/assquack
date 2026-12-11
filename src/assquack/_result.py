from __future__ import annotations

from dataclasses import dataclass

from assquack._artifact import AssquackArtifact
from assquack._asset import AssquackAsset
from assquack._manifest import AssquackManifest


@dataclass(frozen=True, slots=True)
class AssquackResult:
    """One call's publication snapshot alongside its maintained dataset."""

    asset: AssquackAsset
    manifest: AssquackManifest
    incoming_artifact: AssquackArtifact

    @property
    def cached(self) -> bool:
        return self.incoming_artifact.cached

    @property
    def run_id(self) -> str:
        return self.manifest.run_id
