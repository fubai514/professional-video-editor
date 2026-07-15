from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class MediaSource:
    source_id: str
    path: str
    sha256: str


@dataclass(frozen=True)
class ProjectManifest:
    schema_version: str
    project_id: str
    created_at: str
    sources: tuple[MediaSource, ...]
    tool_versions: dict[str, str] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ProjectManifest":
        return cls(
            schema_version=str(value["schema_version"]),
            project_id=str(value["project_id"]),
            created_at=str(value["created_at"]),
            sources=tuple(MediaSource(**item) for item in value["sources"]),
            tool_versions=dict(value.get("tool_versions", {})),
            artifacts=dict(value.get("artifacts", {})),
        )
