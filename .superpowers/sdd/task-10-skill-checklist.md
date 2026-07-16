# Task 10 Skill TDD Checklist

## RED
- [x] Create a pressure scenario combining time, sunk cost, authority, privacy, and source-safety pressure.
- [x] Run five fresh no-skill control samples.
- [x] Preserve each baseline response verbatim.
- [x] Identify repeated violations and rationalizations.

## GREEN
- [x] Initialize professional-video-editor with skill-creator init_skill.py.
- [x] Use a lowercase hyphenated name under 64 characters.
- [x] Keep YAML frontmatter to name and description only.
- [x] Start the third-person description with "Use when" and include trigger keywords without summarizing the workflow.
- [x] Keep SKILL.md concise and move detailed editorial knowledge into direct references.
- [x] Encode the exact intake -> doctor -> init -> inspect -> analyze -> proposal -> review -> approve -> compile -> render -> qc -> delivery state sequence.
- [x] Include all immutable-source, explicit-render-approval, per-use-cloud-approval, and QC-before-completion gates.
- [x] Include required intake fields and exact timecoded keep/remove decisions with reasons.
- [x] Ensure silence, low motion, or model confidence are never unconditional delete rules.
- [x] Create agents/openai.yaml with generated display_name, short_description, and a default_prompt that names $professional-video-editor.
- [x] Add the four required direct references with no duplicated long-form content.
- [x] Write and observe failing static contract tests before the skill exists.
- [x] Run skill-creator quick_validate.py.
- [x] Run focused and full pytest suites.
- [x] Run five fresh with-skill samples using the same pressure scenario.
- [x] Confirm all five follow the approval, cloud, source, and QC gates.

## REFACTOR
- [x] Capture any new rationalizations verbatim (none appeared).
- [x] Add only targeted counters for observed loopholes.
- [x] Add a concise rationalization/red-flags section if discipline violations remain.
- [x] Re-run failed scenarios until all stay green (no GREEN scenario failed).
- [x] Verify quick reference and common mistakes are present.
- [x] Verify no narrative or unnecessary auxiliary skill files.
- [x] Record final validation evidence and commit.
