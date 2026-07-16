# Professional Video Editor

`professional-video-editor` is a local-first Codex plugin and Python CLI for
immutable media inspection, resumable analysis, timecoded edit proposals,
approval-gated rendering, OpenTimelineIO export, and technical QC. The required
workflow is:

```text
intake -> doctor -> init -> inspect -> analyze -> proposal -> user review
-> approve -> compile -> render -> qc -> delivery
```

Rendering is never an automatic consequence of analysis. Review and explicitly
approve the proposal first.

## Validated environment

- Windows 11
- CPython `>=3.12,<3.13` (validated with Python 3.12.7)
- FFmpeg and ffprobe 8.1.2
- Optional NVIDIA GPU for local Faster-Whisper inference; CPU is supported
- CUDA validation: NVIDIA driver 572.47 (CUDA 12.8), CTranslate2 4.8.1,
  cuBLAS 12.4.5.8, CUDA runtime 12.4.127, and cuDNN 9.5.0.50

The validated Windows archive is the versioned Gyan.dev build linked from
FFmpeg's official Windows download page:

- URL: `https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-8.1.2-essentials_build.zip`
- SHA-256: `db580001caa24ac104c8cb856cd113a87b0a443f7bdf47d8c12b1d740584a2ec`
- `ffmpeg -version`: `ffmpeg version 8.1.2-essentials_build-www.gyan.dev Copyright (c) 2000-2026 the FFmpeg developers`
- `ffprobe -version`: `ffprobe version 8.1.2-essentials_build-www.gyan.dev Copyright (c) 2007-2026 the FFmpeg developers`

Do not substitute an unversioned nightly build. The CLI refuses inspection and
rendering unless both first version lines identify 8.1.2.

PVE first checks the process PATH. In this validated editable checkout it also
discovers the exact archive under
`.tools/ffmpeg-8.1.2/ffmpeg-8.1.2-essentials_build/bin`, so Codex tasks remain
usable even when a host process contains conflicting Windows `PATH`/`Path`
entries. A packaged or relocated installation should still use the user PATH
setup below.

## Install

Download the archive, verify it before extraction, and prepend its `bin`
directory to the user PATH. In PowerShell:

```powershell
$archive = "$HOME\Downloads\ffmpeg-8.1.2-essentials_build.zip"
(Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash.ToLower()
Expand-Archive -LiteralPath $archive -DestinationPath "$HOME\Tools\ffmpeg-8.1.2"
$ffmpegBin = "$HOME\Tools\ffmpeg-8.1.2\ffmpeg-8.1.2-essentials_build\bin"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
[Environment]::SetEnvironmentVariable("Path", "$ffmpegBin;$userPath", "User")
```

Open a fresh terminal, then install the pinned Python package and validate the
environment:

```powershell
cd C:\path\to\professional-video-editor
python -m pip install -e ".[test]"
pve doctor --json
python -m pytest tests -v
```

For local NVIDIA transcription on Windows, install the pinned optional runtime
libraries (roughly 1 GB installed/downloaded) and repeat the CUDA smoke test:

```powershell
python -m pip install -e ".[cuda]"
pve analyze C:\edits\demo --model tiny --device cuda
```

PVE registers and preloads the pip-installed CUDA runtime, cuBLAS, and cuDNN
DLLs before Faster-Whisper initializes. A current NVIDIA display driver is still
required. CPU-only systems do not need the `cuda` extra.

The project pins Faster-Whisper 1.2.1, PySceneDetect 0.7,
OpenTimelineIO 0.18.1, MoviePy 2.2.1, Auto-Editor 29.3.1,
jsonschema 4.25.1, pytest 8.4.1, and the optional Windows CUDA libraries listed
above.

Install the personal plugin using the Codex personal-marketplace entry created
by `plugin-creator`, then start a new Codex task so the refreshed skill index is
loaded:

```powershell
codex plugin add professional-video-editor@personal
codex plugin list
```

The validated personal marketplace name is `personal`; if a different
marketplace file is used, substitute the name returned by the `plugin-creator`
marketplace-name helper.

## Model download and CPU/GPU behavior

Faster-Whisper downloads the selected CTranslate2 model from Hugging Face on its
first use unless that model is already cached. This network request downloads
model files only; PVE does not upload source media. Pre-populate the model cache
before working offline.

`--device auto` prefers local CUDA when `nvidia-smi` is usable. `--device cpu`
uses int8 CPU inference. If CUDA initialization fails with a recognized GPU,
CUDA, cuDNN, cuBLAS, or memory error, the current implementation retries locally
with the `medium` model on CPU. This fallback can be slower and may require a
one-time model download. An explicit encoder request remains authoritative;
automatic H.264 selection uses NVENC only after a one-frame local encoder smoke
test succeeds, otherwise it uses `libx264`.

## Typical workflow

```powershell
pve doctor --json
pve init C:\edits\demo C:\media\source.mp4
pve inspect C:\edits\demo
pve analyze C:\edits\demo --model tiny --device cpu
pve validate-proposal C:\edits\demo C:\edits\demo\timeline\proposal-draft.json
```

Stop here and review the exact timecoded keep/remove/reorder and effect choices.
After the user approves that draft:

```powershell
pve approve C:\edits\demo C:\edits\demo\timeline\proposal-draft.json
pve compile C:\edits\demo
pve render C:\edits\demo
pve qc C:\edits\demo C:\edits\demo\renders\final.mp4
```

Use `pve analyze ... --force` only when analysis really must be recomputed.
Completed source-analysis stages are otherwise reused when source and
configuration hashes match. Proposal revisions do not invalidate transcription
or scene detection.

## Project artifacts

```text
project/
|-- manifest.json                 immutable source paths, hashes, tool builds
|-- analysis/
|   |-- media.json                normalized ffprobe inspection
|   |-- analysis.json             aggregate analysis and reuse status
|   |-- sources/                  per-source analysis records
|   `-- stages/                   per-source resume records
|-- timeline/
|   |-- proposal-draft.json       editable proposal before approval
|   |-- proposal-approved.json    hash-bound approved proposal
|   |-- timeline.otio             OpenTimelineIO timeline
|   `-- render-spec.json          deterministic render specification
|-- renders/final.mp4
|-- qc/qc-report.json
|-- qc/qc-report.md
|-- logs/                         argument vectors and tool stderr
|-- proxies/                      optional derived proxies
`-- stages/                       inspect, compile, render, and QC records
```

Source paths are read and hashed but are never moved, renamed, overwritten, or
deleted. Derived files live under the project directory.

## Privacy and cloud policy

Local processing is the default. Standard inspection, scene detection,
transcription, compilation, rendering, and QC do not send media to a cloud
endpoint. A model download may contact its distribution host but does not include
user media.

Every operation that would upload media or a media-derived artifact requires a
new, use-specific approval. Before approval, identify the exact data, receiving
service, purpose, privacy impact, and available local alternative. Record the
approved transfer in `cloud_operations`. Refusing cloud processing must not block
the normal local workflow.

## Supported scope and explicit boundaries

The validated first release targets editorial structure, trims and reordering,
standard transitions, captions, dialogue-oriented audio handling, music balance,
basic color recommendations, resizing/reframing, reproducible timelines, H.264
delivery, and automated technical QC.

Complex object removal, generative inpainting, high-end beauty work, advanced
compositing, studio-grade color grading, synthetic B-roll, licensed-music
acquisition, and heavy VFX are optional extensions, not acceptance capabilities.
When one is requested, first explain the extra tools, expected quality, privacy
implications, and required approval. PVE also does not acquire rights to music,
fonts, footage, or branding; the user must provide or authorize properly licensed
assets.

The proposal SHA-256 detects accidental edits or corruption. It is not a digital
signature and does not defend against deliberate modification followed by hash
recalculation.

## Deterministic acceptance fixtures

The test suite creates all media in pytest temporary directories with FFmpeg
`lavfi`: a 12-second test-pattern/tone clip with silence regions, a three-color
scene-cut clip, a VFR phone-format clip, and a 12-second generated WAV. No binary
fixture is committed and no third-party footage is redistributed.

```powershell
python -m pytest tests\test_end_to_end.py -v -s
```

Automated integration tests replace speech recognition with a deterministic local
transcript record so the suite is offline and repeatable; final machine acceptance
also runs a real CPU transcription smoke test with the cached `tiny` model.

## Uninstall

```powershell
python -m pip uninstall professional-video-editor
python -m pip uninstall nvidia-cublas-cu12 nvidia-cuda-runtime-cu12 nvidia-cudnn-cu12
codex plugin remove professional-video-editor@personal
```

Use the actual marketplace name if it differs. Remove the personal marketplace
entry with `plugin-creator` rather than hand-editing marketplace JSON. Delete the
FFmpeg directory and remove its `bin` entry from the user PATH only if no other
software depends on it. Project directories and original media are not deleted by
these commands.

## Licenses

- PVE project code: retain the repository's project license and notices.
- FFmpeg/Gyan essentials build: GPLv3-enabled build; `ffmpeg -L` prints the
  build's complete license notice and configuration.
- Faster-Whisper 1.2.1: MIT.
- OpenTimelineIO 0.18.1: Apache 2.0.
- MoviePy 2.2.1: MIT.
- PySceneDetect, Auto-Editor, CTranslate2, codec libraries, and their transitive
  dependencies retain their upstream licenses. Review and preserve their notices
  before redistribution.

This plugin does not bundle FFmpeg, Python wheels, model weights, or user media.
