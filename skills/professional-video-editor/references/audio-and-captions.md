# Audio and Captions

## Mix priorities

1. Make dialogue intelligible and stable.
2. Preserve natural room tone and spatial continuity.
3. Use music and effects to support, never mask, meaning.
4. Meet the approved loudness target without clipping or pumping.

## Dialogue treatment

- Select the cleanest microphone or channel before processing. Repair edits with room tone and short, natural crossfades.
- Apply **denoise with restraint**. Reduce steady noise only as far as needed; stop when speech develops metallic, watery, gated, or breath-suppressed artifacts. Never promise to remove noise that overlaps speech perfectly.
- Use subtractive **EQ** to control rumble, resonance, or harshness. Add presence sparingly and compare at matched loudness; thin audio is not “clean.”
- Use moderate **compression** to reduce distracting level variation while retaining emphasis and breath. Set attack/release from the performance; audible pumping is a defect.
- Automate clip gain before aggressive dynamics. Treat sibilance with focused de-essing rather than broad high-frequency loss.

## Music, effects, and ambience

- Confirm music ownership, license, source, and user policy before proposing it. Bind approved music to a manifest source and document gain, source-in point, and looping.
- Use **ducking** under dialogue with smooth attack and release. Automate around phrases when broadband ducking makes the bed unnaturally breathe.
- Maintain **ambience continuity** across cuts with room tone or matched environmental beds. Preserve intentional perspective changes; do not flatten every location into one noise floor.
- Align effects to visible causes and avoid masking consonants. Check the mix in stereo and on a small mono speaker.

## Loudness

PVE's standard web target is **-16 LUFS integrated**, accepted from **-17 to -15 LUFS**, with true peak at or below **-1 dBTP**. Measure the complete approved render, not isolated clips. If the user explicitly requests a broadcaster or platform specification, record and follow that target; do not silently substitute it for the PVE QC contract.

Use loudness normalization after the final dialogue/music balance. If normalization causes limiting, pumping, or tonal change, correct the mix upstream and remeasure.

## Caption editorial rules

- Caption spoken meaning faithfully. Correct obvious transcription errors against the audio; mark uncertain proper nouns for review.
- Keep cues long enough to read: normally **1-7 seconds**. Short emphatic cues may be briefer when still readable; split dense cues rather than extending far beyond the speech.
- Target about **12-17 characters per second** for general audiences, lowering the rate for children, technical material, or accessibility needs.
- Use no more than **two lines** per cue. Break at phrases or clauses; avoid separating articles, prepositions, names, or auxiliary verbs from their partners.
- Synchronize cue entry/exit to speech while avoiding rapid flicker. Prevent overlaps on the same output track.
- Keep rendered text within at least the **5% picture safe area** on all sides, then account for platform UI, burned-in graphics, faces, and branding.
- Use high contrast, consistent type, and a background/outline that remains legible over changing footage. Inspect at actual delivery resolution.

## Caption proposal notes

Record language, verbatim-versus-edited policy, burned-in versus sidecar format, speaker labels, sound-description policy, styling, and safe-area placement. Identify the source file used by each proposed segment so PVE can validate and QC rendered caption pixels.
