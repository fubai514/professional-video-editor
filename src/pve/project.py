from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .atomic import write_json
from .models import MediaSource, ProjectManifest


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def init_project(project_dir: Path, sources: list[Path]) -> ProjectManifest:
    resolved = [path.resolve(strict=True) for path in sources]
    project_dir.mkdir(parents=True, exist_ok=True)
    for name in ("analysis", "timeline", "renders", "qc", "logs", "proxies", "stages"):
        (project_dir / name).mkdir(exist_ok=True)
    records = tuple(
        MediaSource(f"source-{index:03d}", str(path), _sha256(path))
        for index, path in enumerate(resolved, start=1)
    )
    manifest = ProjectManifest(
        schema_version="1.0",
        project_id=str(uuid4()),
        created_at=datetime.now(timezone.utc).isoformat(),
        sources=records,
        tool_versions={"ffmpeg": "pending", "ffprobe": "pending"},
    )
    write_json(project_dir / "manifest.json", manifest.to_dict())
    return manifest
