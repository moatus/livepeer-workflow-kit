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

## 4. Phase 5 Image App Routing And Contracts

Ask: make the promoted image apps routable through signer-origin discovery and
publish their exact JSON/media contracts.

Observed data:

- `rembg-bg-remove`: Phase 5 added a typed driver-owned image URL/base64
  payload contract. A later operator-override probe found one exact priced
  single-shot route and reached it through the ordinary stock workflow path,
  but the capped call failed with `provider_transport_failed`. Unsigned route
  metadata showed health but no app-relative OpenAPI document, so the exact
  request path/schema is still unresolved and the profile remains unverified.
  Catalog reason: `provider_transport_failed`.
- `real-esrgan-upscale`: Foundation advertised the capability, but captured
  configured discovery did not include a routable priced runner endpoint.
  Catalog reason: `discovery_unroutable`.
- `image-generation/black-forest-labs/FLUX.1-dev`: captured discovery includes
  priced single-shot routes at `45174031628 wei/seconds`, but the exact
  successful request/response schema is unresolved after prior provider
  transport failure before payment. Phase 5 confirmed branch-SDK spend controls
  are available, but did not send a paid workload without a concrete route
  contract. Catalog reason:
  `route_contract_unresolved`.
- `livepeer_image_screen_understanding@v1`: the promoted image drivers now
  solve remote-safe URL/base64 media payloads, but the existing screen
  understanding path still needs a concrete verified advertised vision app
  binding before Gateway executability can be reported honestly.

Desired result: each promoted image profile can be verified with one capped
successful probe and screen-understanding can bind to a concrete profiled
vision app without local filesystem paths crossing the network.
