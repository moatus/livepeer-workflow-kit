# Upstream Proposal Draft: Audio Inputs in Roboflow Inference Workflows

Status: prepared draft, not submitted.

## Problem

`InferencePipeline` injects decoded video frames into an `image` input, while
the workflow kind system has no audio kind and the cv2 loop discards audio.
Portable audio workflows therefore cannot express a timestamped audio input
without an external runtime.

## Proposed compatible addition

1. Add an `audio` workflow kind representing timestamped chunks, with sample
   rate, channel count, encoding, PTS/timebase, and payload/reference fields.
2. Add an optional audio-source callback to `InferencePipeline`; leave the
   existing image callback and video behavior unchanged.
3. When a media source has audio, decode it on the same source lifecycle and
   timebase as video and inject bounded chunks into declared audio inputs.
4. Permit audio-capability blocks to consume an `audio` input without defining
   or opening their own media source.
5. Keep audio decoding optional so current image-only installations do not gain
   mandatory media dependencies.

## Compatibility and tests

- Existing workflow JSON and image-only pipelines remain byte-for-byte
  compatible.
- Workflows declaring audio fail statically with an actionable error when the
  installed runtime lacks audio support.
- Tests cover file A/V, live-source shared timestamps, audio-only media,
  backpressure, cancellation, and source cleanup.
- A marker fixture proves bounded A/V drift and one external upstream open.

The Livepeer session runtime remains the reference integration until upstream
support is released. Submission requires explicit upstream-publication
approval.
