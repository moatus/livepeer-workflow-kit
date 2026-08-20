# Advertised Capability Phase 3 Live Baseline

Date: 2026-08-19
Capture time: 2026-08-19T18:15Z to 2026-08-19T18:21Z
Additional vLLM verification probe: 2026-08-20T00:15:51Z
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

- `vllm/qwen3-coder-30b`: verified on 2026-08-20 by one capped branch-SDK
  generic Gateway CLI probe after the profile schema was aligned to the
  observed OpenAI chat-completion envelope. The probe used
  branch-SDK code from `feat/caller-spend-ceilings` at `859eeed`, request path
  `/v1/chat/completions`, OpenAI request `model: qwen3-coder-30b`,
  `max_tokens=2`, `temperature=0`, `stream=false`, `timeout_seconds=60`, and
  `max_price_wei=100000000000000`. It completed with
  `authorized_wei=42455773258`, `paid_wei=unknown`, `usd=unknown`,
  workflow SHA-256
  `c9e286a2281b69e765848456b54ac3c7ab9b5dd96a9153ec6cf07553e8231947`,
  input SHA-256
  `44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a`, and
  response SHA-256
  `63d9dab4cbc61635fa65e1f74eff6cc7e8bb2c4e2b675d160909223432a8262b`.
  Response details: provider status `completed`, response model
  `qwen3.8-27b`, `finish_reason=length`, `message.role=assistant`,
  `message.content=null`, `message.reasoning="The user"`, usage
  `prompt_tokens=44`, `completion_tokens=2`, `total_tokens=46`. The
  `max_tokens=2` cap caused the observed length-truncated reasoning/null-content
  response; this verifies the raw OpenAI-compatible generic Gateway envelope,
  not a successful non-null typed `livepeer_text_completion@v1` output. The
  workflow/input/response hashes identify unretained non-secret artifacts; raw
  workflow and response artifacts are not committed.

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
- Real priced single-shot app: resolved for the raw vLLM interface profile by
  the capped 2026-08-20 CLI probe above. Exact paid wei and USD remain unknown
  in emitted metadata and are not fabricated.
- Request-path amendment probe: with branch-SDK code from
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
  envelope and returned `model=qwen3.8-27b`, `finish_reason=length`, and
  `message.content=null`; this became the schema-correction input. A single
  confirming capped CLI probe on 2026-08-20 returned the same envelope shape
  with `authorized_wei=42455773258`, `paid_wei=unknown`, `usd=unknown`,
  `message.reasoning="The user"`, and usage 44/2/46, so the raw profile is now
  verified.

## Budget Accounting

Known SDK authorization total from emitted metadata:
`85630754792 wei` (`43174981534 + 42455773258`).
Known paid total from emitted metadata: `0 wei` for failed probes and
`unknown` for the three successful session-bootstrap probes and two successful
capped vLLM probes.

Because the installed SDK does not expose exact paid wei on successful
no-ceiling calls, the precise remaining USD budget cannot be proven from local
metadata. Based on emitted authorization metadata, the remaining approved
budget is approximately the full $10; conservatively, treat the successful
no-ceiling session-bootstrap calls and successful capped vLLM calls as unknown
paid spend until the provider account dashboard is checked.
