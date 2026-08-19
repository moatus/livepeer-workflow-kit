# Advertised Capability Phase 3 Live Baseline

Date: 2026-08-19
Capture time: 2026-08-19T18:15Z to 2026-08-19T18:21Z
Budget approved by user: up to $10 total live spend across advertised-capability Phases 1-5.

This is a minimal accounting note for the reopened Phase 3 amendment. It is not
a gate, evidence schema, or recorded provider mode.

## Live Discovery Sweep

Captured fixtures:

- `tests/fixtures/foundation-discovery-capabilities-2026-08-19.json`
- `tests/fixtures/foundation-discovery-raw-2026-08-19.json`
- `tests/fixtures/orchestrator-discovery-2026-08-19.json`

Live sources checked:

- `https://discovery-service-production-8955.up.railway.app/v1/discovery/capabilities`
- `https://discovery-service-production-8955.up.railway.app/v1/discovery/raw`
- `http://154.61.61.108:8787/discovery` (selected from the raw feed)
- `https://ai-orch.transcode.ninja:48936/discovery`

The configured raw-feed path ranks orchestrator addresses by `(-score,
address)` and attempts the top five. At this capture, the successful
documents among those attempts were `http://154.61.61.108:8787/discovery` and
`https://ai-orch.transcode.ninja:48936/discovery`; `45.137.88.208:48935`,
`ai.chasemedia.io:8935`, and `ai.lpt-3.moudi.network:18936` returned 404 for
`/discovery`. Earlier notes also hand-queried
`https://apps.pon-eth.com:8935/discovery`, but that address was not advertised
by `/v1/discovery/raw`, returned 404 when checked by the configured address,
and is not part of the configured-feed denominator below. Records retained
from that supplemental query are marked as supplemental, not configured-feed
advertisements.

Captured counts:

- Foundation capabilities: 33
- Foundation raw rows: 30
- Orchestrator discovery documents: 2
- Configured-feed advertised app denominator: 33
- Supplemental retained records outside denominator: 21

Configured-feed advertised apps at sweep time:

`chat`, `edit`, `extend`, `extract-conditioning`, `flux-schnell-t2i`, `i2v`,
`ic-lora-generate`, `image`,
`image-generation/black-forest-labs/FLUX.1-dev`, `layer`,
`livepeer-example/flux-klein`, `livepeer-example/hello-world`,
`livepeer-example/realtime-transcription`, `livepeer/parler-tts-mini`,
`moatus/audio-diarized-transcription`,
`moatus/audio-diarized-transcription-stream`, `moatus/florence-2-large`,
`prompt-enhance`, `real-esrgan-upscale`, `restyle`, `retake`, `sam3`,
`streamdiffusion`, `streamdiffusion-sdxl`, `streamdiffusion-sdxl-v2v`,
`style-frame`, `suggest-gap-prompt`, `suggest-layers`, `t2v`,
`transcode/ffmpeg`, `video-creator`, `vllm/qwen3-coder-30b`, `wan22-ti2v`.

## Live Gateway Calls

All application calls used:

```text
python3 -m livepeer_roboflow run --workflow <temp workflow> --provider gateway_sdk --timeout-seconds <N> --json
```

The installed SDK did not expose the spend-control hooks needed for
`--max-price-wei`; a capped preflight failed closed with
`sdk_spend_controls_unavailable` and reported `authorized_wei=0`,
`paid_wei=0`. Subsequent probes used short timeouts and small JSON payloads.

Successful session-bootstrap calls:

- `livepeer-example/hello-world`: generic Gateway block succeeded. Response
  included a session bootstrap object. Provider metadata reported
  `authorized_wei=0`, `paid_wei=unknown`, `usd=unknown`.
- `livepeer-example/flux-klein`: generic Gateway block succeeded. SDK
  discovery price was `45174031628 wei/seconds`. Provider metadata reported
  `authorized_wei=0`, `paid_wei=unknown`, `usd=unknown`.
- `transcode/ffmpeg`: generic Gateway block succeeded. SDK discovery price was
  `22587015814 wei/seconds`. Provider metadata reported `authorized_wei=0`,
  `paid_wei=unknown`, `usd=unknown`.

These three apps are persistent-mode session bootstraps. Persistent generic
calls are out of scope for
`roboflow_livepeer_blocks/livepeer_gateway_call@v1`, so they are retained as
unverified profile notes, not verified Phase 3 generic single-shot profiles.

Failed zero-authorization calls:

- `vllm/qwen3-coder-30b`: `provider_transport_failed` /
  `LivepeerHTTPError`; `authorized_wei=0`, `paid_wei=0`.
- `livepeer/parler-tts-mini`: `provider_transport_failed` /
  `NoRunnerAvailableError`; `authorized_wei=0`, `paid_wei=0`.
- `image-generation/black-forest-labs/FLUX.1-dev`:
  `provider_transport_failed` / `LivepeerHTTPError`; `authorized_wei=0`,
  `paid_wei=0`.

## Profile Verdicts

Verified profiles from actual successful in-scope single-shot live probes:

- None.

Unverified profiles from convention/source evidence or failed/no-route probe:

- `demucs-stem-split`
- `florence-2`
- `livepeer/parler-tts-mini`
- `livepeer-example/hello-world`
- `livepeer-example/flux-klein`
- `moatus/audio-diarized-transcription`
- `moatus/audio-diarized-transcription-stream`
- `moatus/florence-2-large`
- `transcode/ffmpeg`
- `vllm/qwen3-coder-30b`
- `whisper-large-v3-asr`

Research failed records:

- 43 apps have a `research_failed` record with convention/source/probe
  attempt notes under `capability-manifests/`. The configured-feed denominator
  is fully covered; supplemental records from the earlier unadvertised
  `apps.pon-eth.com` query remain clearly labeled as outside the denominator.

## Phase 1 Live Criteria Accounting

- `livepeer-example/hello-world`: a live Gateway call returned a persistent
  session bootstrap object with `authorized_wei=0`, `paid_wei=unknown`, and
  `usd=unknown`. This confirms the observed bootstrap behavior, but it is not
  a verified generic single-shot profile because persistent generic calls are
  out of scope.
- Real priced single-shot app: unresolved/deferred. The capped preflight failed
  closed with `sdk_spend_controls_unavailable`. A later capped branch-SDK
  `vllm/qwen3-coder-30b` single-shot `run_workflow` probe completed with
  nonzero `authorized_wei=43174981534`, but it still reported
  `paid_wei=unknown` and `usd=unknown` and was not a persisted
  `run --workflow <file>` CLI artifact. No additional no-ceiling paid app call
  was run because local metadata could not enforce or directly observe exact
  spend within the approved $10 cap.
- Request-path amendment probe: with
  `PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src` on branch
  `feat/caller-spend-ceilings`, a capped
  `vllm/qwen3-coder-30b` generic call used `request_path:
  /v1/chat/completions` and `max_price_wei=100000000000000`. It reached the
  routed app URL but failed with `provider_transport_failed` / HTTP 404 because
  the runner reported the model id unavailable. No successful profile
  verification was recorded. No provider metadata envelope was emitted on the
  failed workflow; the call failed before payment authorization, so
  `authorized_wei=0`, `paid_wei=0`, and `usd=unknown`.
- vLLM model-binding amendment probes: local LOC catalog evidence distinguishes
  the OpenAI request model `qwen3-coder-30b` from backend_model
  `Qwen/Qwen3-Coder-30B-A3B-Instruct`. A capped branch-SDK attempt using the
  backend_model string failed closed with `native_budget_exceeded` before a
  successful response. A separate installed-SDK capped retry failed before
  provider work with `sdk_spend_controls_unavailable`, `authorized_wei=0`,
  `paid_wei=0`, and `usd=unknown`. After correcting the request model to
  `qwen3-coder-30b`, one capped branch-SDK probe with request path
  `/v1/chat/completions`, `max_price_wei=100000000000000`, and a tiny
  `max_tokens=2` payload completed with `authorized_wei=43174981534`,
  `paid_wei=unknown`, and `usd=unknown`. The response was a chat-completion
  envelope, but it returned `model=qwen3.8-27b`, `finish_reason=length`, and
  `message.content=null`; it does not match the profile worked example/schema,
  so the profile remains unverified.

## Budget Accounting

Known SDK authorization total from emitted metadata: `43174981534 wei`.
Known paid total from emitted metadata: `0 wei` for failed probes and
`unknown` for the three successful session-bootstrap probes.

Because the installed SDK does not expose exact paid wei on successful
no-ceiling calls, the precise remaining USD budget cannot be proven from local
metadata. Based on emitted authorization metadata, the remaining approved
budget is approximately the full $10; conservatively, treat the three
successful no-ceiling calls as unknown paid spend until the provider account
dashboard is checked.
