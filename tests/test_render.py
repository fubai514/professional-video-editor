from __future__ import annotations

import json
from pathlib import Path

import pytest

from pve.models import MediaSource, ProjectManifest
from pve.proposal import proposal_sha256
from pve.tooling import ToolResult


def _render_module():
    try:
        import pve.render as render
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"rendering is not implemented: {exc}")
    return render


@pytest.fixture
def two_clip_render_spec(tmp_path: Path) -> dict[str, object]:
    return {
        "schema_version": "1.0",
        "proposal_sha256": "a" * 64,
        "inspected_media_sha256": "b" * 64,
        "target": {
            "width": 1920,
            "height": 1080,
            "frame_rate": 30000 / 1001,
            "codec": "h264",
            "encoder": "libx264",
            "output_path": str(tmp_path / "renders" / "final-16x9.mp4"),
        },
        "audio_mix": {"dialogue_gain_db": 0.0, "music": None},
        "segments": [
            {
                "source_id": "source-001",
                "source_url": "C:/素材/a b.mp4",
                "source_range": {"start": 1.0, "duration": 3.0},
                "output_range": {"start": 0.0, "duration": 3.0},
                "transition": None,
                "video_transforms": [],
                "audio_gain": -3.0,
                "caption_source": None,
            },
            {
                "source_id": "source-001",
                "source_url": "C:/素材/a b.mp4",
                "source_range": {"start": 5.0, "duration": 2.0},
                "output_range": {"start": 3.0, "duration": 2.0},
                "transition": None,
                "video_transforms": [],
                "audio_gain": 0.0,
                "caption_source": None,
            },
        ],
    }


def _filter_graph(args: list[str]) -> str:
    return args[args.index("-filter_complex") + 1]


def test_render_args_keep_unicode_path_as_one_argument(two_clip_render_spec):
    render = _render_module()

    args = render.build_render_args(two_clip_render_spec)

    assert args[0] == "ffmpeg"
    assert args.count("C:/素材/a b.mp4") == 1
    assert Path(args[-1]).parts[-2:] == ("renders", "final-16x9.mp4")
    assert "shell" not in " ".join(args).lower()


def test_render_args_trim_normalize_and_concat_each_range(two_clip_render_spec):
    render = _render_module()

    args = render.build_render_args(two_clip_render_spec)
    graph = _filter_graph(args)

    assert "[0:v]trim=start=1:duration=3,setpts=PTS-STARTPTS" in graph
    assert "fps=30000/1001" in graph
    assert "scale=1920:1080" in graph
    assert "setsar=1,format=yuv420p" in graph
    assert "[0:a]atrim=start=1:duration=3,asetpts=PTS-STARTPTS,volume=-3dB" in graph
    assert "concat=n=2:v=1:a=0" in graph
    assert "concat=n=2:v=0:a=1" in graph
    assert args[args.index("-c:v") + 1] == "libx264"
    assert args[args.index("-movflags") + 1] == "+faststart"


def test_render_args_execute_approved_fades_and_freeze_frames(two_clip_render_spec):
    render = _render_module()
    two_clip_render_spec["target"]["frame_rate"] = 25.0
    two_clip_render_spec["segments"][0]["video_transforms"] = [
        {"name": "fade-in", "duration": 0.25},
        {"name": "freeze-frame", "time_range": {"start": 1.0, "duration": 0.5}},
        {"name": "fade-to-black", "duration": 0.5},
    ]

    graph = _filter_graph(render.build_render_args(two_clip_render_spec))

    assert "split=2[v0freeze0main][v0freeze0ref]" in graph
    assert (
        "[v0freeze0main][v0freeze0ref]"
        "freezeframes=first=25:last=37:replace=25[v0freeze0]"
    ) in graph
    assert "fade=t=in:st=0:d=0.25" in graph
    assert "fade=t=out:st=2.5:d=0.5" in graph
    assert graph.index("fps=25") < graph.index("freezeframes=first=25")
    assert graph.index("freezeframes=first=25") < graph.index("fade=t=out")
    assert graph.index("settb=AVTB") < graph.index("freezeframes=first=25")


def test_render_args_build_approved_crossfades(two_clip_render_spec):
    render = _render_module()
    two_clip_render_spec["segments"][0]["transition"] = {
        "name": "dissolve",
        "duration": 0.5,
    }

    graph = _filter_graph(render.build_render_args(two_clip_render_spec))

    assert "xfade=transition=fade:duration=0.5:offset=2.5" in graph
    assert "acrossfade=d=0.5" in graph


def test_mixed_straight_then_dissolve_uses_common_video_timebase(
    two_clip_render_spec,
):
    render = _render_module()
    first, second = two_clip_render_spec["segments"]
    first["source_range"]["duration"] = 2.0
    first["output_range"]["duration"] = 2.0
    second["source_range"]["duration"] = 3.0
    second["output_range"] = {"start": 2.0, "duration": 3.0}
    second["transition"] = {"name": "dissolve", "duration": 1.0}
    third = {
        **second,
        "source_id": "source-002",
        "source_url": "C:/素材/third 60fps.mp4",
        "source_range": {"start": 0.0, "duration": 2.0},
        "output_range": {"start": 4.0, "duration": 2.0},
        "transition": None,
    }
    two_clip_render_spec["segments"].append(third)

    graph = _filter_graph(render.build_render_args(two_clip_render_spec))
    branches = graph.split(";")

    for label in ("v0", "v1", "v2"):
        branch = next(item for item in branches if item.endswith(f"[{label}]"))
        assert branch.endswith(f",settb=AVTB[{label}]")
    assert graph.count("settb=AVTB") == 3
    assert "[v0][v1]concat=n=2:v=1:a=0[vc1]" in graph
    assert "[vc1][v2]xfade=transition=fade:duration=1:offset=4[vc2]" in graph


def test_subtitle_path_is_filter_escaped_without_shell_quotes(two_clip_render_spec):
    render = _render_module()
    two_clip_render_spec["segments"][0]["caption_source"] = (
        "C:/字幕/it's [final],v1.srt"
    )

    args = render.build_render_args(two_clip_render_spec)
    graph = _filter_graph(args)

    assert "subtitles=filename=C\\:/字幕/it\\'s \\[final\\]\\,v1.srt" in graph
    assert 'subtitles=filename="' not in graph
    assert "C:/字幕/it's [final],v1.srt" not in args


def _write_render_project(project: Path, *, pending: bool = False) -> dict[str, object]:
    project.mkdir()
    for name in ("analysis", "timeline", "renders", "logs", "stages"):
        (project / name).mkdir()
    source = project / "source 素材.mp4"
    source.write_bytes(b"immutable")
    version = "pending" if pending else "ffmpeg version 8.1.2 full build"
    manifest = ProjectManifest(
        schema_version="1.0",
        project_id="00000000-0000-0000-0000-000000000001",
        created_at="2026-07-15T00:00:00+00:00",
        sources=(MediaSource("source-001", str(source), "0" * 64),),
        tool_versions={
            "ffmpeg": version,
            "ffprobe": "pending" if pending else "ffprobe version 8.1.2 full build",
        },
    )
    (project / "manifest.json").write_text(
        json.dumps(manifest.to_dict()), encoding="utf-8"
    )
    (project / "analysis" / "media.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "sources": [
                    {
                        "source_id": "source-001",
                        "probe": {"duration_seconds": 4.0},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    approved = {
        "schema_version": "1.0",
        "status": "approved",
        "goal": "A concise product story",
        "platform": "web",
        "aspect_ratio": "16:9",
        "target_duration_seconds": 2.0,
        "segments": [
            {
                "source_id": "source-001",
                "source_in": 0.0,
                "source_out": 2.0,
                "track": "V1",
                "destination_order": 0,
                "reason": "Use the strongest moment",
            }
        ],
        "audio": {},
        "captions": {},
        "color": {},
        "graphics": {},
        "exports": [],
        "cloud_operations": [],
        "approved_at": "2026-07-15T01:00:00+00:00",
    }
    approved["approval_sha256"] = proposal_sha256(approved)
    (project / "timeline" / "proposal-approved.json").write_text(
        json.dumps(approved), encoding="utf-8"
    )
    spec = {
        "schema_version": "1.0",
        "proposal_sha256": approved["approval_sha256"],
        "inspected_media_sha256": "b" * 64,
        "target": {
            "width": 1920,
            "height": 1080,
            "frame_rate": 25.0,
            "codec": "h264",
            "encoder": "libx264",
            "output_path": str((project / "renders" / "final.mp4").resolve()),
        },
        "audio_mix": {"dialogue_gain_db": 0.0, "music": None},
        "segments": [
            {
                "source_id": "source-001",
                "source_url": str(source),
                "source_range": {"start": 0.0, "duration": 2.0},
                "output_range": {"start": 0.0, "duration": 2.0},
                "transition": None,
                "video_transforms": [],
                "audio_gain": 0.0,
                "caption_source": None,
            }
        ],
    }
    (project / "timeline" / "render-spec.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )
    return spec


def test_dry_run_requires_approval_and_matching_spec_but_runs_no_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    render = _render_module()
    project = tmp_path / "project"
    _write_render_project(project, pending=True)
    monkeypatch.setattr(
        render, "run_tool", lambda _args: pytest.fail("dry-run executed ffmpeg")
    )

    args = render.render_project(project, dry_run=True)

    assert isinstance(args, list)
    assert args[0] == "ffmpeg"
    spec_path = project / "timeline" / "render-spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    spec["proposal_sha256"] = "0" * 64
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ValueError, match="proposal hash"):
        render.render_project(project, dry_run=True)


def test_real_render_refuses_pending_ffmpeg_or_ffprobe(tmp_path: Path):
    render = _render_module()
    project = tmp_path / "project"
    _write_render_project(project, pending=True)

    with pytest.raises(RuntimeError, match="pending"):
        render.render_project(project)


def test_render_refuses_source_output_collision_even_for_dry_run(tmp_path: Path):
    render = _render_module()
    project = tmp_path / "project"
    spec = _write_render_project(project)
    source = spec["segments"][0]["source_url"]
    spec["target"]["output_path"] = source
    (project / "timeline" / "render-spec.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="source"):
        render.render_project(project, dry_run=True)


def test_render_rejects_music_url_not_bound_to_manifest_source(tmp_path: Path):
    render = _render_module()
    project = tmp_path / "project"
    spec = _write_render_project(project)
    spec["audio_mix"] = {
        "dialogue_gain_db": 0.0,
        "music": {
            "source_id": "source-001",
            "source_url": "C:/unapproved/external music.wav",
            "source_in": 0.0,
            "gain_db": -12.0,
            "loop": False,
        },
    }
    (project / "timeline" / "render-spec.json").write_text(
        json.dumps(spec), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="music source"):
        render.render_project(project, dry_run=True)


def test_web_render_runs_distinct_loudnorm_passes_and_writes_bound_logs_and_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    render = _render_module()
    project = tmp_path / "project"
    spec = _write_render_project(project)
    calls: list[list[str]] = []
    measurement = {
        "input_i": "-20.10",
        "input_tp": "-4.20",
        "input_lra": "5.30",
        "input_thresh": "-30.00",
        "target_offset": "0.10",
    }

    def runner(args: list[str]) -> ToolResult:
        calls.append(args)
        if args[-2:] == ["null", "-"]:
            return ToolResult(tuple(args), 0, "", json.dumps(measurement))
        Path(args[-1]).write_bytes(b"rendered")
        return ToolResult(tuple(args), 0, "", "final stderr 素材")

    monkeypatch.setattr(render, "run_tool", runner)

    output = render.render_project(project)

    assert output == project / "renders" / "final.mp4"
    assert output.read_bytes() == b"rendered"
    assert len(calls) == 2
    assert calls[0] != calls[1]
    assert "-ar" in calls[1]
    assert calls[1][calls[1].index("-ar") + 1] == "48000"
    analysis_graph = _filter_graph(calls[0])
    final_graph = _filter_graph(calls[1])
    assert "[vout]" not in analysis_graph
    assert "loudnorm=I=-16:LRA=11:TP=-1.5:print_format=json" in analysis_graph
    assert "measured_I=-20.10" in final_graph
    assert "measured_TP=-4.20" in final_graph
    assert "measured_LRA=5.30" in final_graph
    assert "measured_thresh=-30.00" in final_graph
    assert "offset=0.10:linear=true" in final_graph
    assert json.loads((project / "logs" / "render-pass1-args.json").read_text("utf-8")) == calls[0]
    assert json.loads((project / "logs" / "render-pass2-args.json").read_text("utf-8")) == calls[1]
    assert (project / "logs" / "render-pass2-stderr.txt").read_text("utf-8") == "final stderr 素材"
    stage = json.loads((project / "stages" / "render.json").read_text("utf-8"))
    assert stage["inputs"] == {
        "render_spec": render.file_sha256(project / "timeline" / "render-spec.json"),
        "proposal:approved": spec["proposal_sha256"],
        "tool:ffmpeg": "ffmpeg version 8.1.2 full build",
    }
    assert stage["outputs"] == {"render": str(output)}


def test_failed_render_preserves_existing_output_and_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    render = _render_module()
    project = tmp_path / "project"
    _write_render_project(project)
    output = project / "renders" / "final.mp4"
    output.write_bytes(b"old-final")
    calls = 0

    def runner(args: list[str]) -> ToolResult:
        nonlocal calls
        calls += 1
        if calls == 1:
            measurement = {
                "input_i": "-20",
                "input_tp": "-4",
                "input_lra": "5",
                "input_thresh": "-30",
                "target_offset": "0",
            }
            return ToolResult(tuple(args), 0, "", json.dumps(measurement))
        Path(args[-1]).write_bytes(b"partial")
        return ToolResult(tuple(args), 1, "", "encoder exploded 素材")

    monkeypatch.setattr(render, "run_tool", runner)

    with pytest.raises(RuntimeError, match="encoder exploded"):
        render.render_project(project)

    assert output.read_bytes() == b"old-final"
    assert (project / "logs" / "render-pass2-stderr.txt").read_text("utf-8") == "encoder exploded 素材"
    assert not (project / "stages" / "render.json").exists()
    assert not list(output.parent.glob(".*.tmp*.mp4"))


def test_zero_byte_cached_render_is_not_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    render = _render_module()
    project = tmp_path / "project"
    _write_render_project(project)
    calls: list[list[str]] = []
    measurement = {
        "input_i": "-20",
        "input_tp": "-4",
        "input_lra": "5",
        "input_thresh": "-30",
        "target_offset": "0",
    }

    def runner(args: list[str]) -> ToolResult:
        calls.append(args)
        if args[-2:] == ["null", "-"]:
            return ToolResult(tuple(args), 0, "", json.dumps(measurement))
        Path(args[-1]).write_bytes(b"fresh-render")
        return ToolResult(tuple(args), 0, "", "")

    monkeypatch.setattr(render, "run_tool", runner)
    output = render.render_project(project)
    output.write_bytes(b"")

    returned = render.render_project(project)

    assert returned == output
    assert output.read_bytes() == b"fresh-render"
    assert len(calls) == 4


def test_auto_encoder_uses_nvenc_only_when_ffmpeg_lists_and_opens_it(
    monkeypatch: pytest.MonkeyPatch,
):
    render = _render_module()
    observed: list[list[str]] = []

    def runner(args: list[str]) -> ToolResult:
        observed.append(args)
        if args[-2:] == ["null", "-"]:
            return ToolResult(tuple(args), 0, "", "")
        return ToolResult(
            tuple(args),
            0,
            " V..... h264_nvenc NVIDIA NVENC H.264 encoder\n",
            "",
        )

    monkeypatch.setattr(render, "run_tool", runner)

    assert render._detect_encoder() == "h264_nvenc"
    assert observed[0] == ["ffmpeg", "-hide_banner", "-encoders"]
    assert observed[1][-4:] == ["h264_nvenc", "-f", "null", "-"]


def test_auto_encoder_falls_back_when_listed_nvenc_cannot_open(
    monkeypatch: pytest.MonkeyPatch,
):
    render = _render_module()

    def runner(args: list[str]) -> ToolResult:
        if args == ["ffmpeg", "-hide_banner", "-encoders"]:
            return ToolResult(
                tuple(args),
                0,
                " V..... h264_nvenc NVIDIA NVENC H.264 encoder\n",
                "",
            )
        return ToolResult(tuple(args), 1, "", "NVENC API is incompatible")

    monkeypatch.setattr(render, "run_tool", runner)

    assert render._detect_encoder() == "libx264"


def test_approved_music_is_manifest_mapped_compiled_and_mixed_before_loudnorm(
    tmp_path: Path,
):
    render = _render_module()
    from pve.proposal import approve_proposal
    from pve.timeline import compile_timeline

    project = tmp_path / "music project"
    project.mkdir()
    for name in ("analysis", "timeline", "renders", "logs", "stages"):
        (project / name).mkdir()
    dialogue_path = "C:/素材/dialogue clip.mp4"
    music_path = "C:/音乐/主题 track.wav"
    manifest = ProjectManifest(
        schema_version="1.0",
        project_id="00000000-0000-0000-0000-000000000002",
        created_at="2026-07-15T00:00:00+00:00",
        sources=(
            MediaSource("source-001", dialogue_path, "0" * 64),
            MediaSource("source-002", music_path, "1" * 64),
        ),
        tool_versions={"ffmpeg": "pending", "ffprobe": "pending"},
    )
    (project / "manifest.json").write_text(
        json.dumps(manifest.to_dict()), encoding="utf-8"
    )
    (project / "analysis" / "media.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "sources": [
                    {
                        "source_id": "source-001",
                        "probe": {
                            "duration_seconds": 4.0,
                            "video": {"average_frame_rate": 25.0},
                        },
                    },
                    {
                        "source_id": "source-002",
                        "probe": {"duration_seconds": 30.0, "video": None},
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    draft = {
        "schema_version": "1.0",
        "status": "draft",
        "goal": "Music-backed edit",
        "platform": "web",
        "aspect_ratio": "16:9",
        "target_duration_seconds": 2.0,
        "segments": [
            {
                "source_id": "source-001",
                "source_in": 0.0,
                "source_out": 2.0,
                "track": "V1",
                "destination_order": 0,
                "reason": "Opening",
            }
        ],
        "audio": {
            "dialogue_gain_db": -2.5,
            "music": {
                "source_id": "source-002",
                "source_in": 0.5,
                "gain_db": -15.0,
                "loop": True,
            },
        },
        "captions": {},
        "color": {},
        "graphics": {},
        "exports": [],
        "cloud_operations": [],
    }
    draft_path = tmp_path / "music draft.json"
    draft_path.write_text(json.dumps(draft), encoding="utf-8")

    approve_proposal(project, draft_path)
    _otio_path, spec_path = compile_timeline(project)
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    args = render.build_render_args(spec)
    graph = _filter_graph(args)

    assert spec["audio_mix"] == {
        "dialogue_gain_db": -2.5,
        "music": {
            "source_id": "source-002",
            "source_url": music_path,
            "source_in": 0.5,
            "gain_db": -15.0,
            "loop": True,
        },
    }
    assert args.count(dialogue_path) == 1
    assert args.count(music_path) == 1
    music_index = args.index(music_path)
    assert args[music_index - 3 : music_index + 1] == [
        "-stream_loop",
        "-1",
        "-i",
        music_path,
    ]
    assert "volume=-2.5dB[dialogue]" in graph
    assert "atrim=start=0.5:duration=2" in graph
    assert "volume=-15dB[music]" in graph
    assert "amix=inputs=2:duration=first:normalize=0" in graph
    assert graph.index("amix=inputs=2") < graph.index("loudnorm=I=-16")


def test_music_reusing_dialogue_source_keeps_one_looped_input(
    two_clip_render_spec,
):
    render = _render_module()
    source = two_clip_render_spec["segments"][0]["source_url"]
    two_clip_render_spec["audio_mix"] = {
        "dialogue_gain_db": 0.0,
        "music": {
            "source_id": "source-001",
            "source_url": source,
            "source_in": 0.0,
            "gain_db": -18.0,
            "loop": True,
        },
    }

    args = render.build_render_args(two_clip_render_spec)

    assert args.count(source) == 1
    source_index = args.index(source)
    assert args[source_index - 3 : source_index + 1] == [
        "-stream_loop",
        "-1",
        "-i",
        source,
    ]


def test_cli_render_supports_dry_run(tmp_path: Path, capsys, monkeypatch):
    _render_module()
    from pve.cli import main

    project = tmp_path / "project"
    expected = ["ffmpeg", "-i", "C:/素材/a b.mp4"]
    monkeypatch.setattr("pve.cli.render_project", lambda path, dry_run=False: expected)

    assert main(["render", str(project), "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == expected
