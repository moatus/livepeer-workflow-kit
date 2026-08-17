# Decision 005 — Runtime Recipes for Whole-Media Products

## Context

Auto-Clipper turns a finite recording into ranked, captioned vertical clips.
Roboflow Workflows can portably process frames, but cutting a recording,
burning timed captions, producing several media files, and assembling a
publishing handoff are whole-media operations. Putting those operations in
custom Roboflow source or ffmpeg blocks would undo the vanilla-Roboflow and
ingest-as-library boundaries established by the roadmap.

The existing session runtime already owns source resolution, audio, budgets,
lifecycle, events, artifacts, and search. It needs a reusable way to compose
those responsibilities around an ordinary portable Roboflow frame workflow
without adding a pack-specific branch to the CLI or runtime.

## Options

1. Add source, cutting, captioning, and publishing blocks to the Roboflow graph.
2. Add an Auto-Clipper-specific CLI command and runtime branch.
3. Let packs declare a registered, typed runtime recipe whose stages surround
   an unchanged portable Roboflow workflow.

## Choice

Choose option 3.

- A pack may name a registered runtime recipe and provide typed, bounded
  defaults for its stages. Recipe selection is generic; unknown recipes fail
  validation before execution.
- Stock Roboflow continues to execute portable image-input workflow JSON.
  Workflow JSON contains no media source, audio capture, cutting, caption
  rendering, ffmpeg, or publishing blocks.
- The session runtime materializes a finite source once, owns batch audio
  transcription, invokes a dynamically discovered ranking capability, renders
  bounded artifacts locally, and normalizes every stage into the existing
  events + artifacts + search contract.
- Auto-Clipper uses the existing `run-session auto-clipper` surface. Optional
  tuning is expressed through generic typed pack inputs, not new
  product-specific global CLI flags.
- Rendering emits portrait clips, sidecar captions, ranked-moment and clip
  manifests, and a publish-ready handoff manifest. It never publishes
  externally; publishing remains an explicit approval boundary.
- Stage budgets are enforced before paid calls and before and after each media
  artifact is rendered. Provider selection remains explicit and never silently
  falls back.

## Consequences and verification

- Runtime recipes become a reusable extension point for future whole-media
  products while the graph boundary remains vanilla Roboflow.
- Phase 4 T2 must prove a finite recording URL is materialized once, real
  word-timestamped transcription and on-network ranking are budgeted, and at
  least one checksummed 9:16 captioned MP4 plus its manifests are retrievable.
- Phase 4 T3 remains environmentally blind: the evaluator receives only the
  packaged plugin, credentials, and recording URL.
- Subject-tracking and demo-quality judgment remain T4 concerns. The automated
  gate proves structural reframing and captions, not subjective editorial
  quality.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`, Phase 4 execution boundary and
  exit criteria.
- `../proposal/livepeer-agent-media-product-overview.md`, flagship execution
  path and publishing handoff.
- `../proposal/livepeer-agent-media-product-spec.md`, workflow runtime,
  capability, artifact, in-scope, and runtime-gap contracts.
