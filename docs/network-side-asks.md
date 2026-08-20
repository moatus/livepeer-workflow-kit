# Network-Side Asks

Date: 2026-08-20

## 1. Signer-Origin Discovery Routing

Ask: make these supplemental-orchestrator-advertised apps routable through
signer-origin discovery for the configured token, or confirm the intended app
names.

Observed data:

- `whisper-large-v3-asr`: token-derived SDK discovery returned
  `NoRunnerAvailableError`; supplemental
  `https://apps.pon-eth.com:8935/discovery` advertises a single-shot `/app`
  runner. Latest observed price: `6132365891 wei/seconds`.
- `demucs-stem-split`: token-derived SDK discovery returned
  `NoRunnerAvailableError`; supplemental
  `https://apps.pon-eth.com:8935/discovery` advertises a single-shot `/app`
  runner. Latest observed price: `6132365891 wei/seconds`.
- `livepeer/parler-tts-mini`: token-derived SDK discovery returned
  `NoRunnerAvailableError`; supplemental
  `https://ai-orch.transcode.ninja:48936/discovery` advertises a single-shot
  `/app` runner.

Likely network-side issue: orchestrator registration, signer-origin filtering,
or app naming mismatch between public advertisement and token-routable
discovery.

## 2. Parler Price Metadata

Ask: publish non-empty `price_info` for `livepeer/parler-tts-mini`.

Observed data:

- Supplemental discovery advertises `livepeer/parler-tts-mini` with empty
  `price_info`.
- Branch SDK capped call-path check fails before authorization:
  `Numeric max_price requires runner price metadata or payment_unit`.
- Because capped spend is unenforceable without price metadata, no Parler
  workload probe was run.
- Unsigned route discovery found OpenAPI and health routes on the supplemental
  app URL, including `POST /v1/audio/speech`, `POST /v1/tts`, and
  `GET /v1/models`.

## 3. Per-App Schema Publication

Ask: publish each app's request/response schema as either app-relative
`/openapi.json` or `schema_url` in discovery.

Observed data:

- `whisper-large-v3-asr`: supplemental app URL returned
  `GET /health -> 200 {"status": "ok"}`; `GET /openapi.json`, `/healthz`,
  `/v1/audio/transcriptions`, and `/` returned 404. Final capped POST to the
  advertised app URL returned HTTP 404 with body `404: Not Found` before
  payment.
- `demucs-stem-split`: supplemental app URL returned
  `GET /health -> 200 {"status": "ok"}`; `GET /openapi.json`, `/healthz`,
  `/v1/audio/transcriptions`, and `/` returned 404. Final capped POST to the
  advertised app URL returned HTTP 404 with body `404: Not Found` before
  payment.
- `livepeer/parler-tts-mini`: supplemental app URL returned OpenAPI, but the
  observed JSON request fields for `POST /v1/audio/speech` and `POST /v1/tts`
  do not match the current kit-side unverified profile or typed-driver request
  shape.

Desired result: interface profiles can be verified from published schemas
instead of probe archaeology.
