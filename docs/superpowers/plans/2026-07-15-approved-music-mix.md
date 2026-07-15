# Approved Music Mix Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Carry manifest-bound approved music through proposal validation, timeline compilation, and deterministic FFmpeg mixing.

**Architecture:** Proposal owns the source-ID-only user contract, timeline resolves it through the immutable manifest, and render owns input-loop and filter-graph construction. Each boundary uses a closed JSON schema.

**Tech Stack:** Python 3.12, jsonschema 4.25.1, pytest 8.4.1, FFmpeg 8.1.2 argv generation.

## Global Constraints

- Never accept an arbitrary music path; resolve only a validated manifest source ID.
- All subprocess arguments remain lists with `shell=False` in the established runner.
- Do not run real media rendering, network access, or downloads in tests.
- Preserve approval, tool-version, loudnorm, logging, stage, and atomic-output gates.

---

### Task 1: Proposal music validation

**Files:**
- Modify: `src/pve/schemas/proposal.schema.json`
- Modify: `src/pve/proposal.py`
- Test: `tests/test_proposal.py`

**Interfaces:**
- Consumes: `validate_proposal(value, manifest, durations)`.
- Produces: validated `audio.dialogue_gain_db` and source-ID-only `audio.music`.

- [ ] Write tests for valid music, unknown source ID, non-finite dialogue/music gains, and invalid music source-in.
- [ ] Run `python -m pytest tests/test_proposal.py -v` and confirm the new tests fail.
- [ ] Extend the closed schema and semantic validator with finite/source membership checks.
- [ ] Re-run the focused test and confirm it passes.

### Task 2: Render-spec normalization

**Files:**
- Modify: `src/pve/schemas/render-spec.schema.json`
- Modify: `src/pve/timeline.py`
- Test: `tests/test_timeline.py`
- Test: `tests/test_render.py`

**Interfaces:**
- Consumes: approved `audio` and `ProjectManifest.sources`.
- Produces: closed `audio_mix` with manifest-mapped music URL or null.

- [ ] Write a real draft-to-approval-to-compile regression asserting exact `audio_mix` values.
- [ ] Run the focused regression and confirm `audio_mix` is missing.
- [ ] Add schema and compiler normalization with defaults `dialogue_gain_db=0.0`, `music=null`.
- [ ] Re-run proposal/timeline tests and confirm they pass.

### Task 3: FFmpeg dialogue/music mix

**Files:**
- Modify: `src/pve/render.py`
- Test: `tests/test_render.py`

**Interfaces:**
- Consumes: render-spec `audio_mix`.
- Produces: unique music input argv, optional list-form looping, gain-before-amix graph, loudnorm-after-amix graph.

- [ ] Extend the integration regression to assert Unicode argv integrity, both bus volumes, amix, and loudnorm ordering; add same-source deduplication/loop coverage.
- [ ] Run `python -m pytest tests/test_render.py -v` and confirm failures identify missing music input/mix behavior.
- [ ] Add music input collection, loop option placement, output-duration trim, dialogue/music gains, and amix before loudnorm.
- [ ] Run proposal/timeline/render focused suites, full pytest, compileall, and diff check.
- [ ] Append Task 8 report evidence and commit the repair.
