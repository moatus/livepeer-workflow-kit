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
- `https://ai-orch.transcode.ninja:48936/discovery`
- `https://apps.pon-eth.com:8935/discovery`

Captured counts:

- Foundation capabilities: 33
- Foundation raw rows: 30
- Orchestrator discovery documents: 2
- Advertised app denominator: 54

Advertised apps at sweep time:

`ace-step-t2m`, `chat`, `demucs-stem-split`, `drive-upload`, `edit`,
`extend`, `extract-conditioning`, `ffmpeg-palette`, `ffmpeg-resize`,
`ffmpeg-watermark`, `florence-2`, `flux-dev`, `flux-schnell`,
`flux-schnell-t2i`, `github-release-asset`, `i2v`, `ic-lora-generate`,
`image`, `image-generation/black-forest-labs/FLUX.1-dev`, `kokoro-tts`,
`layer`, `linear-create-issue`, `livepeer-example/flux-klein`,
`livepeer-example/hello-world`, `livepeer-example/realtime-transcription`,
`livepeer/parler-tts-mini`, `moatus/audio-diarized-transcription`,
`moatus/audio-diarized-transcription-stream`, `moatus/florence-2-large`,
`nemo-diarized-asr`, `notion-page`, `prompt-enhance`,
`real-esrgan-upscale`, `rembg-bg-remove`, `restyle`, `retake`, `sam3`,
`sdxl-t2i`, `slack-send-file`, `streamdiffusion`,
`streamdiffusion-sdxl`, `streamdiffusion-sdxl-v2v`, `style-frame`,
`suggest-gap-prompt`, `suggest-layers`, `t2v`, `transcode/ffmpeg`,
`video-creator`, `vllm/qwen3-coder-30b`, `wan-21-t2v`, `wan-22-i2v`,
`wan-22-ti2v`, `wan22-ti2v`, `whisper-large-v3-asr`.

## Live Gateway Calls

All application calls used:

```text
python3 -m livepeer_roboflow run --workflow <temp workflow> --provider gateway_sdk --timeout-seconds <N> --json
```

The installed SDK did not expose the spend-control hooks needed for
`--max-price-wei`; a capped preflight failed closed with
`sdk_spend_controls_unavailable` and reported `authorized_wei=0`,
`paid_wei=0`. Subsequent probes used short timeouts and small JSON payloads.

Successful calls:

- `livepeer-example/hello-world`: generic Gateway block succeeded. Response
  included a session bootstrap object. Provider metadata reported
  `authorized_wei=0`, `paid_wei=unknown`, `usd=unknown`.
- `livepeer-example/flux-klein`: generic Gateway block succeeded. SDK
  discovery price was `45174031628 wei/seconds`. Provider metadata reported
  `authorized_wei=0`, `paid_wei=unknown`, `usd=unknown`.
- `transcode/ffmpeg`: generic Gateway block succeeded. SDK discovery price was
  `22587015814 wei/seconds`. Provider metadata reported `authorized_wei=0`,
  `paid_wei=unknown`, `usd=unknown`.

Failed zero-authorization calls:

- `vllm/qwen3-coder-30b`: `provider_transport_failed` /
  `LivepeerHTTPError`; `authorized_wei=0`, `paid_wei=0`.
- `livepeer/parler-tts-mini`: `provider_transport_failed` /
  `NoRunnerAvailableError`; `authorized_wei=0`, `paid_wei=0`.
- `image-generation/black-forest-labs/FLUX.1-dev`:
  `provider_transport_failed` / `LivepeerHTTPError`; `authorized_wei=0`,
  `paid_wei=0`.

## Profile Verdicts

Verified profiles from actual successful live probes:

- `livepeer-example/hello-world`
- `livepeer-example/flux-klein`
- `transcode/ffmpeg`

Unverified profiles from convention/source evidence or failed/no-route probe:

- `demucs-stem-split`
- `florence-2`
- `livepeer/parler-tts-mini`
- `moatus/audio-diarized-transcription`
- `moatus/audio-diarized-transcription-stream`
- `moatus/florence-2-large`
- `vllm/qwen3-coder-30b`
- `whisper-large-v3-asr`

Research failed records:

- The remaining 43 advertised apps each have a `research_failed` record with
  convention/source/probe attempt notes under `capability-manifests/`.

## Budget Accounting

Known SDK authorization total from emitted metadata: `0 wei`.
Known paid total from emitted metadata: `0 wei` for failed probes and
`unknown` for the three successful session-bootstrap probes.

Because the installed SDK does not expose exact paid wei on successful
no-ceiling calls, the precise remaining USD budget cannot be proven from local
metadata. Based on emitted authorization metadata, the remaining approved
budget is approximately the full $10; conservatively, treat the three
successful no-ceiling calls as unknown paid spend until the provider account
dashboard is checked.
