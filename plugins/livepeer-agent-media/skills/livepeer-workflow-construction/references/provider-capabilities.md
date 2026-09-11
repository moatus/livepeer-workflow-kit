# Livepeer Provider Calls

Read this only when a workflow contains Livepeer blocks or the user asks for a
direct Livepeer capability call.

## Choosing a Provider

Inspect `blocks --json` or `describe-block BLOCK_TYPE --json` for the selected
block's Livepeer metadata:

```bash
livepeer-roboflow blocks --json
livepeer-roboflow describe-block roboflow_livepeer_blocks/livepeer_text_completion@v1 --json
```

Use only providers listed for that block and respect `executability` reasons.
Do not retry through a different provider unless the user explicitly changes
the provider choice.

Catalog executability means the request/response contract is verified, not
that live capacity exists right now. Before the first paid run of a selected
Gateway app, preflight with `doctor --provider gateway_sdk --network-discovery
--gateway-application <app>`; `gateway_no_runner_available` means reroute or
wait, not local misconfiguration.

## Access

`endpoint` needs configured endpoint API access, for example
`LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY` and optionally
`LIVEPEER_OPEN_CLEARINGHOUSE_URL`.

`gateway_sdk` uses configured Gateway SDK access, for example
`LIVEPEER_GATEWAY_TOKEN`, and optionally accepts `--max-price-wei` to hard-cap
spend:

```bash
livepeer-roboflow run --workflow workflow.json --provider gateway_sdk --timeout-seconds 5 --json
livepeer-roboflow run --workflow workflow.json --provider gateway_sdk --max-price-wei POSITIVE_INTEGER --timeout-seconds 5 --json
```

If discovery finds a compatible application whose price metadata is missing, a
numeric ceiling fails closed by default. The person launching the run may
explicitly accept that risk:

```bash
livepeer-roboflow run --workflow workflow.json --provider gateway_sdk --max-price-wei POSITIVE_INTEGER --allow-unpriced-gateway-spend --timeout-seconds 5 --json
```

This keeps the ceiling for authorizations with known wei amounts, but an
unknown-price authorization is outside that ceiling. The Gateway account
allowance and timeout are its safeguards. Use the flag only with the user's
explicit authorization, and never add it to workflow JSON or block inputs. It
does not solve missing routing or missing request/response schemas.

Never place credentials in workflow JSON, command arguments, generated files,
or handoffs. Use `--timeout-seconds` with `run` and
`--operation-timeout-seconds` with `stream` to bound Livepeer provider work.
Realtime transcription streams at ~1x media duration; background long runs and
keep building.

## Retained Diarized Transcription

The optional live-media launcher can select a reviewed persistent WebSocket
application supplied by `moatus_workflows_plugin`. Preflight the exact app
before the first paid reservation:

```bash
WORKFLOWS_PLUGINS=moatus_workflows_plugin \
  livepeer-roboflow doctor --provider gateway_sdk --network-discovery \
  --gateway-application nemo-diarized-asr --json
```

Then select the capability, protocol profile, and application as launcher
policy rather than workflow fields:

```bash
WORKFLOWS_PLUGINS=moatus_workflows_plugin \
  livepeer-roboflow-live-media SOURCE video.workflow.json \
  --audio-mode stream \
  --audio-capability audio.diarized_transcription.stream \
  --audio-profile livepeer.audio-diarized-transcription.websocket@v1 \
  --audio-application nemo-diarized-asr \
  --jsonl-output events.jsonl
```

The live-media launcher also accepts `--allow-unpriced-gateway-spend` for an
SDK reservation surface without `max_price` and `payment_authorizer` hooks.
Use it only with explicit user authorization. It cannot create capacity:
`NoRunnerAvailableError` or `provider_transport_failed` after discovery means
wait or select another reviewed application, and the interface profile remains
unverified. A failed reservation that reports no charged side effect is useful
availability evidence, not protocol-verification evidence.

To exercise a caller-owned runner without Livepeer discovery or payment, bind
the reviewed profile directly at the live-media launcher boundary:

```bash
WORKFLOWS_PLUGINS=moatus_workflows_plugin \
  livepeer-roboflow-live-media https://www.twitch.tv/CHANNEL video.workflow.json \
  --audio-mode stream \
  --provider endpoint \
  --audio-capability audio.diarized_transcription.stream \
  --audio-profile livepeer.audio-diarized-transcription.websocket@v1 \
  --audio-application nemo-diarized-asr \
  --audio-endpoint-url http://RUNNER_HOST:8080 \
  --jsonl-output events.jsonl
```

This is a real endpoint call, not `--fake-capability-client`. The capability
driver still supplies the WebSocket route, PCM framing, finish control, and
event parsing, making it an interface-compatibility test of the same runner
protocol. Keep the URL outside workflow JSON. The launcher supplies no TLS or
authentication; use HTTPS or a trusted LAN. A successful terminal session is
interface evidence, not sustained realtime evidence. Compare accepted audio
media duration with wall time and check for a growing acknowledgement or
transcript backlog before claiming realtime capacity.

Streaming JSONL keeps the exact runner event type and raw envelope under
`payload`. Consume `state` for normalized provisional/final handling. The
terminal `transcript.session.finished` event and runner `is_final=true` map to
`state=final`; `session.snapshot` and `audio.frame.received` are lifecycle and
transport acknowledgements, not transcript segments.

## Operator Route Overlay

`LIVEPEER_GATEWAY_ORCHESTRATORS` is an operator route overlay. It may be set
beside `LIVEPEER_GATEWAY_TOKEN`; when non-empty, its comma-separated routes
replace the orchestrator routes parsed from the composite token. It is
runtime/operator configuration: never place the overlay, the token, or any
provider setting in workflow JSON. This section is the normative owner of the
overlay contract.

## Capability Discovery

Use capability discovery when the user needs a specific offering beyond the
installed block schema. Keep local reviewed support separate from live network
advertisements:

```bash
livepeer-roboflow capabilities --offline --json
livepeer-roboflow search --task transcribe --configured-only --json
```

For a whole-network inventory, follow `Livepeer Surface Discovery` in the main
skill. Its two read-only source APIs are the Gateway signer feed at
`https://signer.pymthouse.com/discover-orchestrators` and the authenticated LOC
catalog at `GET https://loc.cloudspe.com/v1/capabilities` with `X-API-Key`.
Never scrape the LOC portal, expose its API key or browser session, or infer
that an advertised entry has a compatible local profile or live capacity.

`livepeer-roboflow capabilities --json` normalizes configured discovery and
safe fallbacks; inspect `result.manifest.discovery`. Workflow authoring still
uses `blocks` and `describe-block`, while an exact Gateway capacity check uses
`doctor --provider gateway_sdk --network-discovery --gateway-application
APPLICATION`.
