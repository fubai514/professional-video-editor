# Approved Music Mix Design

## Contract

The proposal `audio` object remains closed and keeps optional `notes`. It adds
an optional finite `dialogue_gain_db` and optional closed `music` object with
only `source_id`, finite nonnegative `source_in`, finite `gain_db`, and boolean
`loop`. Music is selected only by a manifest source ID; external paths are not
accepted. Missing dialogue gain normalizes to `0.0`, and missing music
normalizes to `null`.

The compiled render spec always contains closed `audio_mix` data. Its music
entry, when present, includes the approved source ID and parameters plus the
immutable manifest-mapped `source_url`. Proposal validation rejects unknown
music sources and non-finite numeric values before approval.

## Render data flow

The renderer includes the music URL in its ordered unique inputs. If music
loops, `-stream_loop -1` is placed as list arguments immediately before the
single `-i` for that unique source. The completed dialogue sequence receives
`dialogue_gain_db`; music is trimmed from `source_in` to the computed output
duration, timestamp-reset, and receives `gain_db`. The two buses feed
`amix=inputs=2:duration=first:normalize=0`; web loudnorm follows the mix.

If music and dialogue use the same immutable source, the source is still input
once; input looping is safe because dialogue trim ranges remain bounded.
Without music, the existing dialogue-only graph remains unchanged except for
the explicit dialogue bus gain.

## Failure and test policy

Approval, render-spec hash, required-tool, two-pass loudnorm, atomic output,
and stage-record gates remain unchanged. Tests use no renderer process: a real
draft is approved and compiled, then its argv/filter graph is inspected. Unit
tests also cover unknown IDs, non-finite values, Unicode/space paths, input
deduplication, and loop option placement.
