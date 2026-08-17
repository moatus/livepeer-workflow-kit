# Output Contract

A successful Auto-Clipper session provides:

- runtime-owned session and event identifiers
- word-timestamped transcript data
- ranked moments with source-relative start and end times
- one or more portrait video clips
- caption sidecars and renderer-burned captions
- a clips manifest whose `captions_burned: true` field attests the renderer
  path, plus a publish-ready manifest
- usage, payment, and budget metadata

Use `artifacts list`, then `artifacts get` for every output delivered to the
user. Accept an artifact only when retrieval reports `verified: true` and the
manifest contains its checksum. Confirm selected moments are inside the source
duration and clips are portrait before calling the task complete.
