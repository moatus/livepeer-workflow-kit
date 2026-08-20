# Advertised Capability Phase 4 Audio Live Evidence

Date: 2026-08-20
Budget approved by user: up to $10 total live spend across advertised-capability Phases 1-5.

This note records the batched Phase 4 audio profile verification lane for
`whisper-large-v3-asr`, `demucs-stem-split`, and
`livepeer/parler-tts-mini`. It is not a gate, evidence schema, or acceptance
claim.

All SDK checks used a local branch SDK checkout on `PYTHONPATH`:

```text
PYTHONPATH=<livepeer-python-gateway checkout>/src:$PYTHONPATH
```

The branch SDK was `livepeer-python-gateway` branch
`feat/caller-spend-ceilings` at `859eeed`. Signature inspection confirmed
`runner_selector(max_price, payment_authorizer)`,
`call_runner(max_price, payment_authorizer)`, and
`call_runner(runner_url)` support before any provider workload call.

Command shapes used, with credentials expanded only in process memory:

```text
python3 - <<'PY'
load_dotenv(".env")
parsed = livepeer_gateway.parse_token(os.environ["LIVEPEER_GATEWAY_TOKEN"])
env = {
  "LIVEPEER_GATEWAY_SIGNER_URL": parsed["signer"],
  "LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON": json.dumps(parsed["signer_headers"]),
  "LIVEPEER_GATEWAY_ORCHESTRATORS": "<supplemental-orchestrator-url>"
}
runtime = create_livepeer_runtime(
  provider="gateway_sdk",
  max_price_wei="100000000000000",
  timeout_seconds="<20|30>",
  environ=env,
)
run_async_sync(runtime.execute(GenericGatewayCallDriver(), {...}))
PY
```

Cap-path preflights used direct branch-SDK `runner_selector(...)` followed by
`call_runner(runner=<candidate>, max_price=1, payment_authorizer=<refuse>)`.
The recorded paid workload attempts below include the d2ab414 attempts and the
final capped branch-SDK diagnostics in this lane. The post-review refresh after
f93961a7 used only unsigned GET requests with an 8-second client timeout
against public discovery, OpenAPI, health, and route metadata URLs; it did not
load credentials, signer settings, or payment hooks. For the self-signed
supplemental HTTPS route reproduction, TLS certificate verification was
disabled for those unsigned GET requests.

The final capped diagnostics used this command shape, with credentials expanded
only in process memory and never printed:

```text
PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src:${PYTHONPATH:-} python3 - <<'PY'
load_dotenv(".env")
parsed = livepeer_gateway.parse_token(os.environ["LIVEPEER_GATEWAY_TOKEN"])
cursor = await livepeer_gateway.runner_selector(
  orchestrators=["https://apps.pon-eth.com:8935"],
  app="<whisper-large-v3-asr|demucs-stem-split>",
  signer_url=parsed["signer"],
  signer_headers=parsed["signer_headers"],
  max_price=10000000000,
  payment_authorizer=<record-and-cap-at-60000000000-wei>,
  timeout=8.0,
)
await livepeer_gateway.call_runner(
  runner=cursor.candidates[0],
  payload=<tiny-inline-wav-json>,
  method="POST",
  signer_url=parsed["signer"],
  signer_headers=parsed["signer_headers"],
  max_price=10000000000,
  payment_authorizer=<same-authorizer>,
  timeout=<12|15>,
)
PY
```

## Route Discovery

Token-derived configured SDK discovery did not return exact candidates for:

- `whisper-large-v3-asr`: `NoRunnerAvailableError`
- `demucs-stem-split`: `NoRunnerAvailableError`
- `livepeer/parler-tts-mini`: `NoRunnerAvailableError`

Current public Foundation discovery still listed `livepeer/parler-tts-mini`,
`moatus/audio-diarized-transcription`,
`moatus/audio-diarized-transcription-stream`, and
`transcoding-with-captions/whisper` as audio-adjacent apps. It did not list
`whisper-large-v3-asr` or `demucs-stem-split`.

Supplemental orchestrator documents exposed candidate evidence. These
supplemental addresses are outside the configured Foundation/raw denominator;
they are diagnostic sources for this blocked lane, not required profile
routing:

- `https://apps.pon-eth.com:8935/discovery`: `whisper-large-v3-asr`,
  single-shot `/app`. The d2ab414 preflight recorded
  `6169462517 wei/seconds`; the later unpaid route refresh observed
  `6138554438 wei/seconds`; the final capped workload diagnostic observed
  `6132365891 wei/seconds`.
- `https://apps.pon-eth.com:8935/discovery`: `demucs-stem-split`,
  single-shot `/app`. The d2ab414 preflight recorded
  `6169462517 wei/seconds`; the later unpaid route refresh observed
  `6138554438 wei/seconds`; the final capped workload diagnostic observed
  `6132365891 wei/seconds`.
- `https://ai-orch.transcode.ninja:48936/discovery`:
  `livepeer/parler-tts-mini`, single-shot `/app`, no `price_info`.

Unsigned route GETs against those candidates found:

- `whisper-large-v3-asr`
  (`https://apps.pon-eth.com:8935/apps/runner_kdnwtjmu/app`): `GET /health`
  returned `200 {"status": "ok"}`. `GET /openapi.json`, `/healthz`,
  `/v1/audio/transcriptions`, and `/` returned 404. No real work endpoint or
  request contract was discovered.
- `demucs-stem-split`
  (`https://apps.pon-eth.com:8935/apps/runner_4uskiy3l/app`): `GET /health`
  returned `200 {"status": "ok"}`. `GET /openapi.json`, `/healthz`,
  `/v1/audio/transcriptions`, and `/` returned 404. No real work endpoint or
  request contract was discovered.
- `livepeer/parler-tts-mini`
  (`https://ai-orch.transcode.ninja:48936/apps/runner_4gwkeie7/app`):
  `GET /openapi.json` and `/healthz` returned 200. OpenAPI advertised
  `POST /v1/audio/speech` and `POST /v1/tts` with `application/json` request
  bodies, and `GET /v1/models` returned a model list. The observed OpenAPI
  request fields for both JSON routes do not match the shipped Parler profile
  or typed-driver request shape; `/v1/tts` is recorded in the unverified
  profile only as the likely route. The discovery record still omitted price
  metadata, so no capped paid workload probe was run.
- The configured audio-adjacent `moatus/audio-diarized-transcription`
  candidates on `ai-orch.transcode.ninja` returned OpenAPI with
  `POST /v1/audio/transcriptions`, but that endpoint expects
  `multipart/form-data` with a binary `file` field plus form fields such as
  `model`, `language`, `response_format`, and diarization options. That route
  is evidence that reachable ASR work is app-relative and multipart; it does
  not verify the JSON `audio.base64` `whisper-large-v3-asr` profile.

## Cap Preflights

For `whisper-large-v3-asr` and `demucs-stem-split`, a direct branch-SDK
`call_runner` preflight in d2ab414 against the then-supplemental candidate
with `max_price=1` and a refusing `payment_authorizer` raised
`PriceCeilingExceeded` before any authorization callback:

```text
Runner advertised price 6169462517 wei/seconds exceeds max_price 1 wei/seconds
authorization_calls=0
```

For `livepeer/parler-tts-mini`, the d2ab414 capped call-path check failed
before authorization because the runner had no price metadata:

```text
Numeric max_price requires runner price metadata or payment_unit
authorization_calls=0
```

No Parler provider workload probe was run because spend control was not
provable for that route.

## Capped Workload Probes

`whisper-large-v3-asr`:

- Shape: generic Gateway JSON call, app `whisper-large-v3-asr`, tiny inline
  WAV payload, `response_format=verbose_json`, `language=en`.
- Route source: supplemental `apps.pon-eth.com` orchestrator discovery.
- SDK advertised-price ceiling: d2ab414 used
  `max_price_wei=100000000000000`, timeout 20 seconds. The final direct
  branch-SDK diagnostic used `max_price=10000000000 wei/seconds`, timeout 12
  seconds, and a local authorizer that would refuse cumulative probe
  authorization above `60000000000 wei`.
- Final diagnostic request URL:
  `https://apps.pon-eth.com:8935/apps/runner_kdnwtjmu/app`.
- Outcome: direct SDK `LivepeerHTTPError`, HTTP status 404, body excerpt
  `404: Not Found`.
- Post-review diagnosis: this attempt targeted the runner root (`/`), but the
  refreshed unpaid route discovery did not find a published OpenAPI document
  or app-relative work endpoint for the current supplemental candidate.
- Cost metadata: no successful provider metadata envelope was emitted. The
  final direct branch-SDK diagnostic reached HTTP 404 before any payment
  challenge or authorization callback, so it recorded `authorized_wei=0`,
  `paid_wei=0`, `usd=0`. The older d2ab414 paid root-path script still did not
  capture the runtime authorization counter.
- Profile status: remains unverified; no schema or worked example was updated.

`demucs-stem-split`:

- Shape: generic Gateway JSON call, app `demucs-stem-split`, tiny inline WAV
  payload, `stems=["vocals"]`, `format=wav`.
- Route source: supplemental `apps.pon-eth.com` orchestrator discovery.
- SDK advertised-price ceiling: d2ab414 used
  `max_price_wei=100000000000000`, timeout 30 seconds. The final direct
  branch-SDK diagnostic used `max_price=10000000000 wei/seconds`, timeout 15
  seconds, and a local authorizer that would refuse cumulative probe
  authorization above `60000000000 wei`.
- Final diagnostic request URL:
  `https://apps.pon-eth.com:8935/apps/runner_4uskiy3l/app`.
- Outcome: direct SDK `LivepeerHTTPError`, HTTP status 404, body excerpt
  `404: Not Found`.
- Post-review diagnosis: this attempt targeted the runner root (`/`), but the
  refreshed unpaid route discovery did not find a published OpenAPI document
  or app-relative work endpoint for the current supplemental candidate.
- Cost metadata: the d2ab414 paid root-path script captured
  `authorized_wei=0`, `paid_wei=0`, `usd=unknown`. The record did not capture
  `LivepeerHTTPError.status_code`, URL, or body excerpt. The final direct
  branch-SDK diagnostic reached HTTP 404 before any payment challenge or
  authorization callback, so it recorded `authorized_wei=0`, `paid_wei=0`,
  `usd=0`.
- Profile status: remains unverified; no schema or worked example was updated.

## Deferred LIVE Criteria Status

Phase 4 audio [LIVE] remains unmet for all three promoted apps:

- `whisper-large-v3-asr`: unverified; configured SDK route absent, supplemental
  candidate has price metadata and health but no discovered work endpoint or
  request contract; the final capped root-path JSON workload returned HTTP 404
  before payment.
- `demucs-stem-split`: unverified; configured SDK route absent, supplemental
  candidate has price metadata and health but no discovered work endpoint or
  request contract; the final capped root-path JSON workload returned HTTP 404
  before payment.
- `livepeer/parler-tts-mini`: unverified; configured SDK route absent,
  supplemental route exposes real JSON work endpoints but omits price metadata,
  and the OpenAPI request fields do not match the shipped profile/typed-driver
  shape, so no spend-controlled workload probe was run.

Known additional authorized wei from captured Phase 4 metadata: `0`.
The failed d2ab414 ASR paid attempt did not emit a known authorization counter,
so it is not included in that known total. The post-review route refresh added
`0` known authorized wei because it used only unsigned GET requests. The final
capped workload diagnostics added `0` known authorized wei because both HTTP
404 responses arrived before any payment challenge or authorization callback.

Cumulative advertised-capability Phase 1-4 known authorized total from durable
records: `85630754792 wei` (`43174981534 + 42455773258` from the Phase 3/vLLM
records, plus `0` known Phase 4 audio wei). Phase 3 session-bootstrap calls
that ran without a ceiling remain unbounded in authorization policy and unknown
in emitted paid/total-spend metadata; the known total above therefore counts
only durable captured authorization counters. The d2ab414 ASR attempt used an
SDK `max_price_wei=100000000000000` advertised-price ceiling, not a strict
total-spend cap. If a bounded diagnostic estimate is needed for that one
attempt, the d2ab414 advertised price multiplied by timeout gives
`6169462517 wei/seconds * 20 seconds = 123389250340 wei`; this is an estimate,
not proof of a total spend cap or actual paid wei. Exact paid wei and USD
remain unknown for successful branch-SDK calls; the final capped POSTs did not
authorize or pay because both failed at HTTP 404 before payment.
