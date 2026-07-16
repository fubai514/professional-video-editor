# Troubleshooting PVE

Diagnose the failing PVE state and repair its inputs; do not skip ahead. Preserve versioned artifacts and successful atomic stage records so a safe rerun can resume.

## Doctor and initialization

| Symptom | Check | Resolution |
|---|---|---|
| `pve doctor --json` exits 2 | `available` and full version strings | Install/expose FFmpeg and ffprobe 8.1.2, then rerun doctor |
| Manifest tool version is `pending` | `manifest.json` tool versions | Rerun the supported detection/inspection path; render and delivery remain blocked |
| Source cannot be opened | Path, permissions, regular-file status | Ask for a readable source or corrected path; do not move, rename, chmod, or set attributes on it |
| Unicode/space path fails | Argument construction | Pass each path as its own process argument; never concatenate uploaded paths into a shell command |

If initialization partially fails, inspect the error and project directory before retrying. Do not delete or alter a source to make a manifest entry succeed.

## Inspect and analyze

**Probe failure:** Run doctor, confirm the file is readable, and inspect stderr. A damaged or unsupported source should be reported with its source ID; create a derived technical proxy only through `pve inspect --create-proxies` when inspection identifies the need.

**Analysis failure:** Read the per-source status in the versioned analysis summary. Retry failed sources after correcting the model/device/runtime problem. Use `--force` only when intentional recomputation is required; do not discard reusable successful work.

**Weak detector confidence:** Review transcript, picture, performance, and neighboring context. Convert uncertain markers into proposal alternatives rather than deterministic cuts.

## Proposal and approval

**Validation errors:** Fix the draft, not the schema. Check required closed-schema fields, known `source_id` values, finite in/out points, source duration bounds, sorted unique `destination_order`, non-overlapping ranges, reasons, manifest-bound music, and disclosed approved cloud operations.

**Approval mismatch or changed draft:** Return to the visible draft, validate it, request approval again, and rerun `pve approve`. Never recompute or hand-edit the approval hash to bless a changed proposal.

**Compile blocked:** Confirm the canonical approved proposal exists, its integrity checksum matches, and its sources still resolve through the manifest. Do not edit the generated OTIO or render specification to bypass proposal validation.

## Render failures

- Confirm compile completed for the same approved proposal and that the render spec is unchanged.
- Read the stored FFmpeg stderr and stage record. Correct the approved proposal or source/tool problem at the owning stage.
- Treat a partial, zero-byte, or stale file as a failed render. Do not relabel it as a deliverable.
- If a creative fix changes timing, transforms, audio, captions, graphics, or exports, revise and reapprove the proposal before recompiling.
- Resume from valid completed stages; atomic records may be reused only when their recorded inputs still match.

## QC failures

| Finding | Investigate | Repair path |
|---|---|---|
| Decode failure | FFmpeg stderr, corrupt packet, truncated output | Fix render inputs/spec and rerender |
| Duration or A/V drift | Segment ranges, transitions, frame rate, stream starts | Correct proposal/spec through the owning stage, then rerender |
| Loudness outside -17 to -15 LUFS | Dialogue/music balance and normalization | Remix upstream; keep true peak at or below -1 dBTP |
| Unexpected black/freeze | Exact detected ranges versus declared effects | Repair accidental frames or declare an intentional timed effect through approval |
| Caption overlap/lines/safe box | Cue IDs and affected ranges | Retiming, rebreak, or reposition captions; rerender and rerun QC |
| Provenance/hash mismatch | Approved proposal, render spec, render stage output | Recompile/rerender from matching immutable artifacts |

A QC execution crash is not a failed-content report and not a pass. Repair the tool or parse failure and rerun `pve qc`. A structured failed report requires a corrected approved workflow and another QC run; a hash, ffprobe readout, decode-only check, or manual watch cannot clear it.
