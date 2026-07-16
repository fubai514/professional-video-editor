from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from pve.cli import main


def cli(argv: list[str]) -> int:
    """Run the real in-process command dispatcher used by the installed CLI."""
    return main(argv)


def _ffmpeg_bin() -> Path:
    resolved = shutil.which("ffmpeg")
    if resolved is not None:
        return Path(resolved).parent
    candidates = sorted(
        (Path(__file__).parents[1] / ".tools" / "ffmpeg-8.1.2").glob(
            "ffmpeg-8.1.2-*_build/bin"
        )
    )
    if not candidates:
        raise RuntimeError(
            "FFmpeg 8.1.2 is required; install it or prepend its bin directory to PATH"
        )
    return candidates[0]


def _run_ffmpeg(args: list[str]) -> None:
    completed = subprocess.run(
        [str(_ffmpeg_bin() / "ffmpeg.exe"), "-hide_banner", "-loglevel", "error", *args],
        shell=False,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        raise RuntimeError(f"fixture generation failed: {completed.stderr.strip()}")


@pytest.fixture
def generated_media(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Generate deterministic, redistributable lavfi media without binary fixtures."""
    media = tmp_path / "generated-media"
    media.mkdir()
    ffmpeg_bin = _ffmpeg_bin()
    monkeypatch.setenv("PATH", f"{ffmpeg_bin}{os.pathsep}{os.environ.get('PATH', '')}")

    talking_head = media / "talking-head.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=640x360:rate=30:duration=12",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=12",
            "-filter_complex",
            "[1:a]volume=0.08,volume=0:enable=between(t\\,3\\,5)+between(t\\,8\\,10)[a]",
            "-map",
            "0:v",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-movflags",
            "+faststart",
            str(talking_head),
        ]
    )

    scene_cuts = media / "scene-cuts.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=640x360:r=30:d=3",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=640x360:r=30:d=3",
            "-f",
            "lavfi",
            "-i",
            "color=c=green:s=640x360:r=30:d=3",
            "-filter_complex",
            "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]",
            "-map",
            "[v]",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(scene_cuts),
        ]
    )

    vfr_phone = media / "vfr-phone.mp4"
    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=360x640:rate=30:duration=9",
            "-vf",
            "setpts=if(lt(T\\,3)\\,PTS\\,if(lt(T\\,6)\\,3/TB+(PTS-3/TB)*2\\,9/TB+(PTS-6/TB)*0.5))",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            str(vfr_phone),
        ]
    )

    _run_ffmpeg(
        [
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=220:sample_rate=48000:duration=12",
            "-af",
            "volume=0.08",
            "-c:a",
            "pcm_s16le",
            str(media / "music.wav"),
        ]
    )
    return talking_head


def write_fixture_proposal(project: Path, status: str) -> Path:
    """Write a minimal proposal against the first inspected source."""
    proposal = {
        "schema_version": "1.0",
        "status": status,
        "goal": "Demonstrate a concise approved edit",
        "platform": "web",
        "aspect_ratio": "16:9",
        "target_duration_seconds": 4.0,
        "segments": [
            {
                "source_id": "source-001",
                "source_in": 0.5,
                "source_out": 4.5,
                "track": "V1",
                "destination_order": 0,
                "reason": "Keep an active test-pattern section for acceptance QC",
            }
        ],
        "audio": {"dialogue_gain_db": 0.0},
        "captions": {},
        "color": {},
        "graphics": {},
        "exports": [{"name": "final", "format": "mp4"}],
        "cloud_operations": [],
    }
    path = project / "timeline" / "proposal-draft.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(proposal, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path
