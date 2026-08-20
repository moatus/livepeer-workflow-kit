# Advertised Capability Phase 4 Audio Live Evidence

Date: 2026-08-20
Budget approved by user: up to $10 total live spend across advertised-capability Phases 1-5.

This note records the batched Phase 4 audio profile verification lane for
`whisper-large-v3-asr`, `demucs-stem-split`, and
`livepeer/parler-tts-mini`. It is not a gate, evidence schema, or acceptance
claim.

All SDK checks used:

```text
PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src:$PYTHONPATH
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
  timeout_seconds="<25|45>",
  environ=env,
)
run_async_sync(runtime.execute(GenericGatewayCallDriver(), {...}))
PY
```

Cap-path preflights used direct branch-SDK `runner_selector(...)` followed by
`call_runner(runner=<candidate>, max_price=1, payment_authorizer=<refuse>)`.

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

Supplemental orchestrator documents exposed route evidence:

- `https://apps.pon-eth.com:8935/discovery`: `whisper-large-v3-asr`,
  single-shot `/app`, `6169462517 wei/seconds`.
- `https://apps.pon-eth.com:8935/discovery`: `demucs-stem-split`,
  single-shot `/app`, `6169462517 wei/seconds`.
- `https://ai-orch.transcode.ninja:48936/discovery`:
  `livepeer/parler-tts-mini`, single-shot `/app`, no `price_info`.

The profile manifests do not require those orchestrator addresses as routing;
the addresses are provenance for the attempted lane only.

## Cap Preflights

For `whisper-large-v3-asr` and `demucs-stem-split`, a direct branch-SDK
`call_runner` preflight against the supplemental candidate with `max_price=1`
and a refusing `payment_authorizer` raised `PriceCeilingExceeded` before any
authorization callback:

```text
Runner advertised price 6169462517 wei/seconds exceeds max_price 1 wei/seconds
authorization_calls=0
```

For `livepeer/parler-tts-mini`, the same capped call-path check failed before
authorization because the runner had no price metadata:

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
- Cap: `max_price_wei=100000000000000`, timeout 20 seconds.
- Outcome: `provider_transport_failed / LivepeerHTTPError`.
- Cost metadata: no successful provider metadata envelope was emitted; the
  first direct script did not capture the runtime authorization counter.
- Profile status: remains unverified; no schema or worked example was updated.

`demucs-stem-split`:

- Shape: generic Gateway JSON call, app `demucs-stem-split`, tiny inline WAV
  payload, `stems=["vocals"]`, `format=wav`.
- Route source: supplemental `apps.pon-eth.com` orchestrator discovery.
- Cap: `max_price_wei=100000000000000`, timeout 30 seconds.
- Outcome: `provider_transport_failed / LivepeerHTTPError`.
- Cost metadata: captured `authorized_wei=0`, `paid_wei=0`,
  `usd=unknown`.
- Profile status: remains unverified; no schema or worked example was updated.

## Deferred LIVE Criteria Status

Phase 4 audio [LIVE] remains unmet for all three promoted apps:

- `whisper-large-v3-asr`: unverified; configured SDK route absent, supplemental
  capped workload failed without a schema-valid response.
- `demucs-stem-split`: unverified; configured SDK route absent, supplemental
  capped workload failed before authorization with no schema-valid response.
- `livepeer/parler-tts-mini`: unverified; configured SDK route absent,
  supplemental route omitted price metadata so no spend-controlled workload
  probe was run.

Known additional authorized wei from captured Phase 4 metadata: `0`.
The failed ASR attempt did not emit a known authorization counter, so it is not
included in that known total.
