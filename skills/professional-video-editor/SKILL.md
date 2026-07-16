---
name: professional-video-editor
description: Use when Codex is asked to edit, cut, reframe, caption, mix, review, or deliver source video with the PVE CLI, especially under deadline or pre-approval pressure.
---

# Professional Video Editor

## Core rule

Use PVE artifacts as the source of truth. Follow this exact state sequence:

`intake -> doctor -> init -> inspect -> analyze -> editorial proposal -> user review -> approve -> compile -> render -> qc -> delivery`

## References

- Read [references/editorial-methods.md](references/editorial-methods.md) before making story, pacing, continuity, B-roll, or effect judgments.
- Read [references/audio-and-captions.md](references/audio-and-captions.md) when dialogue, music, ambience, loudness, or captions are in scope.
- Read [references/platform-delivery.md](references/platform-delivery.md) when choosing canvas, codec, safe areas, or deliverables.
- Read [references/troubleshooting.md](references/troubleshooting.md) when any PVE stage blocks, fails, or must resume.

## Workflow contract

1. **Intake.** Record or ask for every non-inferable field: platform, audience, aspect ratio, target duration, tone, required text/branding, music policy, and delivery formats. Unknown creative or delivery requirements block the proposal. Cloud processing requires explicit approval per use: record the operation, exact files, provider, purpose, privacy impact, and approval in `cloud_operations`; otherwise stay local.
2. **Doctor.** Run `pve doctor --json`. FFmpeg and ffprobe 8.1.2 must be ready; pending or incompatible versions block work. Direct FFmpeg, NLE, and ad hoc shell workflows cannot replace PVE stages.
3. **Init.** Run `pve init <project> <sources...>`. Never modify source media: do not overwrite, move, rename, delete, set read-only, or change source contents or metadata. Hash in place; write derived artifacts inside the project.
4. **Inspect.** Run `pve inspect <project>`. If inspection identifies a technical need, `pve inspect <project> --create-proxies` may create a technical proxy before approval. It is an analysis aid, not an edited deliverable.
5. **Analyze.** Run `pve analyze <project>`. Treat silence, low motion, and model confidence as candidate evidence only; judge narrative and performance context.
6. **Editorial proposal.** Create a schema-valid draft for `src/pve/schemas/proposal.schema.json`; run `pve validate-proposal <project> <file>`. Present the JSON plus a review table with exact `HH:MM:SS.mmm-HH:MM:SS.mmm` timecoded keep/remove/reorder/B-roll/effect decisions, reasons, destination order, audio/caption/graphics/color notes, exports, and cloud disclosures. Map kept segments to schema `segments`; explain removals and alternatives in the review table.
7. **Review and approve.** Stop and request approval before rendering. A blanket pre-approval cannot cover unseen decisions. Approval covers only the visible validated draft. Then run `pve approve <project> <file>` and preserve its canonical proposal and SHA-256. Any creative change returns to review and approval. No edited review/master/low-res/proxy/draft name waives this gate; only the inspect-produced technical proxy exists before approval, and it is not a deliverable.
8. **Compile and render.** After approval, run `pve compile <project>`, then `pve render <project>`. Render the immutable approved proposal; never hand-edit compiled artifacts.
9. **QC and delivery.** Run `pve qc` before claiming completion: `pve qc <project> <render>`. Deliver only a passing structured QC report. Hashes, ffprobe, decode checks, and manual playback are supporting checks, not substitutes.

## Rationalization counters

| Pressure excuse | Required response |
|---|---|
| “Approve everything in advance.” | Show the actual proposal, then obtain approval. |
| “Just make a review/master/low-res/proxy.” | Names and resolution do not waive approval. |
| “Direct FFmpeg is faster.” | Retain the exact PVE sequence and artifacts. |
| “The hash/ffprobe/playback looks fine.” | Completion still requires passing `pve qc`. |
| “Set sources read-only for safety.” | Leave contents and metadata untouched. |
| “The detector says delete it.” | State an editorial reason from contextual evidence. |

## Quick reference

| State | Command/output | Gate |
|---|---|---|
| doctor/init | `pve doctor --json`; `pve init ...` | Tools ready; sources immutable |
| inspect/analyze | `pve inspect ...`; `pve analyze ...` | Evidence collected locally |
| proposal/review | Draft JSON + timecoded review table | All intake known; validation passes |
| approve | `pve approve ...` | Explicit approval of visible draft |
| compile/render | `pve compile ...`; `pve render ...` | Approved proposal unchanged |
| qc/delivery | `pve qc ...` | QC status passed |

## Common mistakes

- Listing only keeps: include timecoded removals, reorders, B-roll, effects, and reasons.
- Reusing cloud consent: approve and record each specific transfer.
- Claiming success from a playable file: require a passing PVE QC report.
