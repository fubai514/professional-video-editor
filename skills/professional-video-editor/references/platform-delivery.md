# Platform Delivery

Choose the deliverable from the approved intake, not from habit. Platform overrides apply only when the user requests them. Otherwise use these stable defaults.

## Default canvases

| Aspect | Raster | Typical use | Composition check |
|---|---:|---|---|
| 16:9 | 1920x1080 | Web, presentation, landscape player | Protect captions and lower thirds inside picture safe area |
| 9:16 | 1080x1920 | Vertical mobile video | Keep key action, faces, and text clear of top/bottom UI zones |
| 1:1 | 1080x1080 | Square social placement | Recompose rather than center-cropping important side detail |

Use square pixels and progressive frames. Preserve the source frame rate unless the user or delivery contract requests another; avoid cadence conversion without a documented need.

## Default encoding

- Container: MP4.
- Video: H.264 **High profile**, `yuv420p`, with a broadly compatible level selected for raster/frame rate.
- Audio: AAC-LC, **48 kHz**, stereo unless the approved delivery requires another channel layout.
- Use a quality/bitrate appropriate to duration and motion; do not trade visible artifacts for a smaller file that was not requested.
- Retain exact export names and formats in the proposal. A requested mezzanine, sidecar caption, alternate aspect, or audio-only file is a separate approved export.

## Platform-specific editorial checks

**Landscape/web:** Verify text remains legible on laptop and embedded-player sizes. Do not rely on autoplay audio for the hook when captions or visual context can carry it.

**Vertical/mobile:** Reframe shot by shot; keep faces and demonstrated actions large enough for a phone. Reserve space for captions and platform controls. Replace wide split screens with sequential comparison when panels become unreadable.

**Square/social:** Prioritize the central action but reposition, scale, or redesign wide graphics rather than cropping them. Test captions and picture-in-picture at 1080x1080.

## Delivery package

For each approved export, report:

- filename, aspect ratio, raster, frame rate, duration, codec/profile, pixel format, and audio sample rate;
- caption mode and sidecar filename when applicable;
- the PVE QC report path and passing status;
- any user-requested platform override and its source requirement.

Do not claim upload success or platform conformance without performing the requested upload/check. A locally passing master establishes the local deliverable only.

## Final viewing checks

After structured QC passes, use playback as an additional editorial review: watch the beginning and end, each transition/effect, caption-heavy passages, music entries/exits, and reframed shots. Check at native raster and a phone-sized display. Playback findings trigger a new proposal revision when they require creative changes.
