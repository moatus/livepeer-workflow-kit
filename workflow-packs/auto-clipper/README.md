# Auto-Clipper

Auto-Clipper is the Phase 4 flagship workflow pack. It turns a finite recording
into ranked, captioned vertical clips and a publish-ready artifact handoff.
Meeting Memory remains the live-session technical demo.

The portable workflow is an ordinary stock-Roboflow image-input graph. The
supervised session runtime owns the recording URL, audio transcription,
word timestamps, moment ranking, cutting, portrait reframing, caption
rendering, budgets, events, artifacts, search, and cleanup.

Run it through the installed product surface:

```bash
livepeer-roboflow resolve-source RECORDING_URL --json
livepeer-roboflow doctor auto-clipper \
  --source RECORDING_URL --provider endpoint --json
livepeer-roboflow run-session auto-clipper \
  --source RECORDING_URL --provider endpoint --json
```

A successful session must produce verified transcript-word, ranked-moment,
clip-manifest, and publish-manifest artifacts plus at least one captioned
portrait clip. External publishing is never automatic; it requires explicit
human approval after the artifacts are reviewed.
