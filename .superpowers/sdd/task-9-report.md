# Task 9 Implementation Report

## Outcome

Implemented structured, reproducible render QC in `pve.qc`, packaged the QC
report schema, and added `pve qc PROJECT RENDER`. Completed QC reports return
pass/fail independently from tool or parser crashes.

## TDD record

- RED 1: `python -m pytest tests/test_qc.py -v` — 11 explicit pytest failures
  because `pve.qc` did not exist.
- GREEN 1: the same command — 11 passed after the minimal `qc_passes`
  implementation.
- RED 2: the same command — 10 expected behavior failures for missing tool
  orchestration, report persistence, cache validation, declared effects,
  subtitles, schema, and CLI behavior; the 11 threshold tests remained green.
- GREEN 2: the same command — 21 passed.
- RED 3: the declaration/profile-cache regression failed because no tools were
  rerun after a declared range changed; GREEN after declared ranges became part
  of the QC profile hash (22 passed).
- RED 4: two regressions failed for an incomplete blackdetect event and caption
  overlap across separate sources; GREEN after strict event parsing and a shared
  output caption track (24 passed).

## Implemented behavior

- Runs list-argv `ffprobe` plus distinct full-decode, loudnorm, blackdetect, and
  freezedetect FFmpeg passes through the existing `shell=False` tool boundary.
- Saves raw argv/stdout/stderr logs atomically and treats spawn/nonzero required
  analysis/parse failures as `QCExecutionError`, without creating a completed
  failed report or QC stage. A completed decode-to-EOF failure is instead a
  technical QC failure.
- Applies inclusive brief thresholds, including `max(0.100, one_frame)` duration
  tolerance and exact 0.050/0.250/1.000 boundaries.
- Subtracts only explicitly named and timed fade/freeze effects from detected
  ranges; those declarations are included in the profile hash so cache reuse is
  invalidated when they change.
- Parses SRT cues and reports positive-duration, same-output-track overlap,
  two-line, and safe-margin failures with cue IDs and affected time ranges.
  Projects with no caption sources produce a stable empty subtitle result.
- Atomically writes schema-valid `qc/qc-report.json`, `qc/qc-report.md`, and the
  `qc` stage bound to render SHA-256 and QC profile SHA-256. Reuse requires a
  valid report, nonempty summary, matching inputs, and internally consistent
  status.
- CLI exits 0 for completed pass, 3 for completed technical failure, and 2 for
  tool, parser, or project-input execution failure.

## Verification

- `python -m pytest tests/test_qc.py -q` — 24 passed in 1.47s.
- `python -m pytest -q` — 176 passed in 10.53s.
- `python -m compileall -q src tests` — exit 0.
- `git diff --check` — exit 0; only Git's existing Windows LF/CRLF notices.
- Offline wheel check:
  `python -m pip wheel . --no-deps --no-build-isolation --no-cache-dir` — exit 0;
  wheel listing contains `pve/schemas/qc.schema.json`.

## Self-review

- Confirmed no render write path exists in QC; all writes are confined to
  project logs, QC reports, and the QC stage.
- Confirmed all external paths remain single argv elements and no command string
  or shell invocation was added.
- Confirmed affected ranges appear both in checks and findings, and
  `qc_passes` is a pure deterministic predicate.
- Confirmed corrupt/missing reports and changed render/profile hashes cannot be
  reused.

## Concerns

- The first wheel-check attempt was blocked by pip's user-cache permissions. It
  was rerun successfully with `--no-cache-dir`; no network or real FFmpeg/model
  execution was used.

## Reviewer-fix RED/GREEN follow-up

### RED evidence

The reviewer regressions were recorded before the fixes and failed for the
expected behavioral reasons: QC trusted spec-only effect declarations and
weakly validated cached artifacts; accepted a trailing partial detector event;
did not fall back from `avg_frame_rate=0/0`; treated silent loudnorm infinities
as an execution crash; rejected binary-float representations of inclusive
thresholds; interpreted freeze ranges without the segment output offset; and
checked only the subtitle anchor rather than the rendered cue box. The
regression names retained in `tests/test_proposal.py`, `tests/test_timeline.py`,
and `tests/test_qc.py` document each reproduced failure.

### Eight reviewer fixes

1. Approval provenance is now enforced through `require_approved`; proposal and
   render-spec schemas accept only closed, validated timed fade/freeze
   declarations, and QC rejects render-spec-only transform tampering before any
   tool runs.
2. Declared exemptions must match the approved segment mapping exactly. Fade
   durations map to the correct segment edge, freeze ranges are segment-local
   and offset into output time, and interval subtraction uses exact overlap
   without a broad tolerance. The resulting declarations remain profile-hash
   inputs.
3. Cache reuse now requires a strict QC stage shape, exact artifact paths,
   nonempty regular outputs, stored SHA-256 values matching both outputs,
   strict JSON without non-finite constants, and recomputed measurements,
   checks, findings, status, and Markdown consistency. Decode and loudness raw
   measurements are persisted so this validation is reproducible.
4. Blackdetect and freezedetect parsing now compares every start/end/duration
   marker count with parsed intervals, so a valid interval followed by a
   partial event is an execution error rather than an empty or partial pass.
5. Probe parsing now tries `avg_frame_rate` and then `r_frame_rate`, accepting
   the first valid positive fraction and failing only when neither is valid.
6. Silent loudnorm `-Infinity` measurements are normalized to JSON `null` and
   produce a completed failed QC report/Markdown `unavailable` result rather
   than invalid JSON or a parser crash.
7. Inclusive duration, A/V drift, loudness, peak, black, and freeze comparisons
   use a small absolute floating-point equality tolerance while still rejecting
   materially out-of-range values.
8. Subtitle validation parses size/alignment settings and evaluates the
   estimated cue box against all safe-area edges, while preserving cue identity
   and affected ranges in findings.

### GREEN and fresh verification

- `python -m pytest tests/test_proposal.py tests/test_timeline.py tests/test_qc.py -v`
  — exit 0; 112 passed in 12.21s.
- `python -m pytest -v` — exit 0; 203 passed in 14.09s.
- `python -m compileall -q src tests` — exit 0; no output.
- `git diff --check` — exit 0; no whitespace errors, only Git's Windows
  LF-to-CRLF notices for the eight modified source/schema/test files.

Reviewer-fix concerns: none. Verification remained local and used only mocked
tool boundaries; no network, real FFmpeg/model execution, or source-media
mutation was introduced.

## Second reviewer-fix follow-up: rendered effects and provenance closure

### RED/GREEN evidence

- Renderer RED: the approved fade/freeze regression could not find any `fade`
  or `freezeframes` filters. GREEN after the normalized segment branch began
  applying deterministic fade filters and frame-indexed `freezeframes` while
  preserving the common `AVTB` timebase and segment duration.
- Provenance RED: output-range-only spec tampering and render-stage spec/output
  mismatches reached the mocked ffprobe boundary. GREEN after QC recomputed the
  complete approved segment mapping and required the current render stage to
  bind approval hash, render-spec SHA-256, and rendered output path.
- Caption RED: five regressions showed the old character/anchor heuristic,
  missing bbox pass, accepted partial bbox output, and caption-content cache
  reuse. GREEN after a mockable libass/bbox pass began checking actual pixel
  bounds, parsing PTS, mapping boxes to active cues, and adding caption content
  SHA-256 values to the profile hash.
- Strict cache RED: eleven regressions demonstrated missing output hashes,
  permissive stage outputs, stale Markdown, NaN JSON, and internally
  contradictory reports. GREEN after exact stage validation, strict JSON,
  content hashes, and deterministic report/check/finding/Markdown recomputation.

### Implemented closure

- Proposal-approved `fade-in`, `fade-out`, and `fade-to-black` effects now emit
  FFmpeg `fade` filters. Approved segment-local `freeze-frame` ranges become
  deterministic `split`/`freezeframes` graph branches at target-frame indices.
- QC accepts an exemption only when the current approved proposal, fully mapped
  render spec, render-stage bindings, and requested rendered file form one
  consistent provenance chain. Segment source/output ranges, transitions,
  transforms, caption source, audio gain, and project audio mix are rederived.
- QC profile hashing now includes the profile/version thresholds, complete
  approval hash, render-spec SHA-256, full render-stage binding, and each
  caption source's content SHA-256.
- Caption safe-area checks use a black target-sized libass render plus FFmpeg
  bbox output. Pixel boxes exactly on the 5% boundary pass; boxes crossing an
  edge fail with cue/range. Spawn, nonzero, malformed, partial, or unmapped bbox
  output is an execution error. Unicode/filter-special paths use the renderer's
  filter-data escaping. No-caption renders run no bbox tool.

### Final verification for this follow-up

- `python -m pytest tests/test_proposal.py tests/test_timeline.py tests/test_render.py tests/test_qc.py -q`
  — 136 passed in 13.90s.
- `python -m pytest -q` — 211 passed in 16.22s.
- `python -m compileall -q src tests` — exit 0.
- `git diff --check` — exit 0; only Git's Windows LF-to-CRLF notices.
- A new wheel recheck command was rejected by safety review because its final
  step recursively removed the temporary wheel directory. No workaround was
  attempted. The earlier offline wheel check already verified packaged schemas,
  and this follow-up adds no package-data path.

Second follow-up concerns: none in implementation or tests. All media/tool
operations remained mocked; no network, real FFmpeg/model execution, or source
mutation occurred.

## Final reviewer-fix follow-up: source binding and bbox frame semantics

### RED/GREEN evidence

- Source provenance RED reached the fail-fast runner after a render segment's
  `source_url` was changed away from its manifest source. GREEN after QC began
  resolving each approved segment's manifest source and requiring the paired
  render segment to use that same source path before any QC tool or cache path.
- Bbox RED rejected legitimate lead-in, inter-cue, and trailing frames that had
  `pts_time` but no bbox coordinates, and treated a cue with no rendered pixels
  as an execution crash. GREEN after frame parsing distinguished empty frames,
  complete boxes, and partial boxes, while uncovered valid cues became
  `not-rendered` subtitle failures in a completed failed QC report.

### Implemented closure

- Every approved/render segment pair is now bound to the manifest by
  `source_id` and a normalized resolved source path. Missing, unknown, or
  mismatched source URLs raise `QCExecutionError` before any runner invocation.
  Unicode and spaces in resolved manifest paths are preserved and covered by a
  regression.
- A bbox frame with `pts_time` and no `x1`/`x2`/`y1`/`y2` fields is a legitimate
  empty frame. Exactly four complete coordinates form a box; any partial,
  duplicated, or malformed coordinate set is an execution error. Empty frames
  outside cues are harmless, while every positive-duration cue must receive at
  least one complete active box or produce a `subtitle-not-rendered` finding
  and failed QC status (CLI exit 3).

### Fresh verification

- `python -m pytest tests/test_qc.py -v` — exit 0; 53 passed in 7.15s.
- `python -m pytest -q` — exit 0; 215 passed in 15.80s.
- `python -m compileall -q src tests` — exit 0; no output.
- `git diff --check` — exit 0; no whitespace errors, only Git's existing
  Windows LF-to-CRLF notices.

Final reviewer-fix concerns: none. All tests used mocked tool boundaries; no
network, real FFmpeg/model execution, source mutation, or derived agents were
used.
