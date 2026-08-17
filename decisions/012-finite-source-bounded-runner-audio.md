# Decision 012 — Finite-Source Bounded Audio on the Development Runner

## Context

Decision 010 introduced `runner` as an explicit T0/T1-only self-hosted
development provider, initially limited to one bounded image operation.
Decision 011 later extended it to Auto-Clipper, where transcription and ranking
remain clearly synthetic recorded providers.

The meeting-memory runtime instead sent its PCM tap to the transcription
runner's true-streaming WebSocket. A local blind evaluation received
`fake streaming transcript ...`. Diagnosis established that:

- the already-running container explicitly set `TRUE_STREAMING_ENGINE=fake`
  and `DEVICE=cpu`;
- the image and source defaults remained `TRUE_STREAMING_ENGINE=nemo`;
- the runner's options response truthfully advertised the fake streaming
  engine, but the product treated any HTTP 200 readiness response as real;
- the canonical bounded `POST /v1/audio/transcriptions` path was separate from
  that fake streaming engine and used cached real CPU Conformer/VAD/speaker
  models; a local diagnostic run over the 5.09-second Phase 3 fixture returned
  non-placeholder text with one segment and 16 words in roughly three minutes;
- the GPU-oriented true-streaming ASR and diarization models were not cached,
  and downloading or switching to them was neither required nor authorized.

Finite media already has a runtime-owned PCM tap derived from the single
upstream fanout. Sending that same tap to a streaming smoke engine is less
truthful than accumulating it once and invoking the runner's real bounded
endpoint at EOF. This is a provider-scope and meeting-memory transport change
beyond Decisions 010 and 011, so it requires a new decision and same-change
governing-document amendments.

## Options

1. Keep the WebSocket path and reject `runner` whenever its streaming engine is
   fake. This is truthful but prevents real local meeting-memory transcription
   even when the bounded CPU endpoint works.
2. Download or switch to GPU-oriented true-streaming models. This changes the
   requested environment, requires model/network work, and is unnecessary for a
   finite fixture.
3. For explicit `provider=runner` finite-source meeting-memory sessions, consume
   the existing PCM tap through EOF and make exactly one real bounded HTTP
   transcription call. Label it non-paid T1 and reject any fake/placeholder
   response.

## Choice

Choose option 3.

- The mode is named `bounded_http_at_eof` and is selected only under the
  explicit `runner` provider with a source plan marked `finite_source=true`.
  There is no implicit provider or transport fallback.
- The runtime opens the existing PCM tap exactly once, incrementally writes one
  PCM WAV while observing the shared upstream-derived media timebase, and makes
  one multipart `POST /v1/audio/transcriptions` only after EOF.
- This is genuine, non-recorded local inference. Results are stamped
  `provider=runner`, `execution_mode=self_hosted`, `payment_handling=none`,
  `testing_tier=T1`, `t2_eligible=false`, `recorded=false`,
  `transport=bounded_http_at_eof`, zero cost, and no paid job/work identifiers.
  Local work units are retained as execution usage but never represented as
  payment or settlement.
- The bounded result fails closed unless it reports `status=success` or
  `status=completed`, used the canonical endpoint, reports positive real work
  units, contains non-empty non-placeholder transcript text, and supplies a
  genuine non-empty ASR model identity. Fake/mock/placeholder/synthetic
  identity patterns are rejected even when compact (for example `fakemodel`).
- The HTTP client collects explicit status fields from the top-level response
  and nested Livepeer/generic lifecycle envelopes. Only `success` and
  `completed` are successful; any other status wins over successful siblings,
  so top-level success can never mask nested `failed`/`error`. Invalid status
  fields raise. Legacy verbose bodies that omit status retain their historical
  success interpretation.
- Transcript and segment text fail when they contain a standalone or compact
  `fake`, `mock`, `placeholder`, or `synthetic` marker anywhere, including
  `synthetic response` and `this is placeholder`. This deliberately accepts
  false positives: genuine speech containing one of those marker substrings is
  rejected because excluding fake T1 proof is more important than recall in
  this development-only path.
- Segment rows are mandatory and are never synthesized from whole-file text.
  Every emitted segment must contain non-empty text plus explicit finite
  numeric `start`/`end` values in the finite audio range. Requested word rows
  are likewise mandatory and must contain non-empty text plus explicit finite
  in-range timestamps. The genuine ASR model identity is preserved in the
  result and every `nemo_bounded_asr` event.
- Bounded events emit canonical `media_start_seconds` and
  `media_end_seconds` on the shared media timebase, with text/model provenance
  in the durable payload. When the raw result exposes the same rows through
  both `events` and `transcript_events`, normalization de-duplicates them by
  producer identity so durable events and search documents contain one
  correctly timed transcript row.
- A fake true-streaming engine is rejected for live-streaming diagnosis. It does
  not invalidate the separate bounded EOF mode when the runner explicitly
  advertises `POST /v1/audio/transcriptions`.
- Finite bounded AV lifecycle is asymmetric by design: video completion does
  not stop the shared source while audio is consuming its finite PCM branch or
  waiting for the one bounded HTTP response. The synchronous HTTP request runs
  in a dedicated child process with a finite request deadline and bounded
  terminate-then-kill shutdown. Cleanup occurs after bounded audio finishes.
  Budget/user cancellation cancels video and audio, stops the source, and
  reaps that child even when client `close()` does not unblock the request; no
  unbounded supervisor join or background worker is accepted.
- Explicit `endpoint` audio requires its production API credential and never
  falls back to a direct runner WebSocket. `gateway_sdk` remains fail-closed
  until its credentialed reserved-session transport is provisioned.
- Live/non-finite sources are rejected before the audio tap is opened. They
  still require a real streaming production provider (`endpoint` or
  `gateway_sdk`) and never fall back to bounded local execution.
- Product code, gates, and evidence producers never start or download a model
  container/model. The mode consumes only an explicitly configured,
  already-running runner URL.
- This T1 path cannot satisfy or replace any T2 evidence requirement. It proves
  single-source lifecycle, bounded adapter integration, real local CPU
  transcription, artifacts, and provenance—not Livepeer discovery, routing,
  payment, settlement, or phase completion.

## Consequences and verification

- A finite Phase 3 blind evaluator may get a real local transcript without
  pretending the fake WebSocket smoke engine is a model.
- A live meeting remains a production-streaming exercise; the development mode
  deliberately refuses it.
- Unit tests cover the one-open PCM materialization, one bounded request,
  provenance, unsuccessful/placeholder/fake response rejection, mandatory
  model identity, explicit segment/word timing, and non-finite rejection.
- Combined AV regressions cover fast video completion plus delayed bounded
  audio, proving no premature source stop or five-second join failure, and
  explicit cancellation propagation across video, audio, source cleanup, and
  a stubborn synchronous HTTP child whose close path does not unblock.
- Plugin packaging regression builds a fresh wheel and plugin, compares the
  bounded runtime sources and meeting-memory guidance inside the wheel
  byte-for-byte with canonical sources, and requires the checked-in
  distribution wheel to equal that deterministic fresh build.
- No paid or external-network inference is part of automated verification.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`: ingestion/runtime provider and
  T1 boundary.
- `../proposal/livepeer-agent-media-product-spec.md`: development provider,
  meeting-memory runtime, and normalized provenance.
- `../proposal/livepeer-agent-media-product-overview.md`: provider and
  meeting-memory finite-source boundary.
- Workspace/kit `AGENTS.md` and `CLAUDE.md`: orientation and validation
  boundary.
- `workflow-packs/meeting-memory/README.md`,
  `workflow-packs/meeting-memory/examples/run.md`, and provider/operator
  guidance: explicit finite-only runner usage and no-T2/no-fallback rules.
