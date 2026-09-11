# Moatus Workflow Plugin

This separately installable plugin owns the reviewed diarized-transcription
runner protocols. Workflow Kit supplies the shared runtime, Gateway SDK
connection adapters, spend controls, and catalog; this package supplies the
runner-specific block, driver, and interface profiles.

Install and enable it locally:

```bash
python3 -m pip install -e extensions/moatus-workflows-plugin
export WORKFLOWS_PLUGINS=moatus_workflows_plugin
livepeer-roboflow search --offline \
  --capability audio.diarized_transcription.stream --json
```

The retained streaming path is selected outside portable workflow JSON. To
select the source-reviewed `nemo-diarized-asr` application for synchronized
live media:

```bash
# Both commands load the nearest .env; use --env-file PATH when needed.
livepeer-roboflow doctor --provider gateway_sdk --network-discovery \
  --gateway-application nemo-diarized-asr --json
livepeer-roboflow-live-media SOURCE VIDEO_WORKFLOW.json \
  --audio-mode stream \
  --audio-capability audio.diarized_transcription.stream \
  --audio-profile livepeer.audio-diarized-transcription.websocket@v1 \
  --audio-application nemo-diarized-asr \
  --jsonl-output events.jsonl
```

For a caller-owned compatible runner, skip Gateway discovery and bind its
HTTP(S) base URL explicitly. This reuses the same block, interface profile,
driver-owned WebSocket route, PCM framing, finish control, and event parsing:

```bash
WORKFLOWS_PLUGINS=moatus_workflows_plugin \
  livepeer-roboflow-live-media https://www.twitch.tv/CHANNEL VIDEO_WORKFLOW.json \
  --audio-mode stream \
  --provider endpoint \
  --audio-capability audio.diarized_transcription.stream \
  --audio-profile livepeer.audio-diarized-transcription.websocket@v1 \
  --audio-application nemo-diarized-asr \
  --audio-endpoint-url http://RUNNER_HOST:8080 \
  --jsonl-output events.jsonl
```

The URL is launcher policy, never workflow JSON. This direct mode performs no
Livepeer discovery, reservation, or payment and is not
`--fake-capability-client`. The launcher does not add authentication or TLS,
so use HTTPS or a trusted LAN for an unauthenticated HTTP runner. Treat a
successful session as protocol evidence, not throughput evidence: sustained
realtime operation additionally requires accepted media duration to keep pace
with wall time without a growing event backlog.

If the installed SDK reservation surface lacks spend-control hooks, the
launcher may add `--allow-unpriced-gateway-spend` only with explicit operator
authorization. It does not bypass discovery or create runner capacity.

Stream JSONL preserves `session.snapshot`, `audio.frame.received`,
`speaker.update`, `transcript.segment`, and `transcript.session.finished` as
distinct event types. The raw runner envelope stays in `payload`; normalized
`state` is `final` when the runner sends `is_final=true` or the terminal
session event. Lifecycle and frame-acknowledgement events are not transcript
segments.

Both the application binding and its interface profile remain `unverified`:
the WebSocket protocol is confirmed from sibling runner source. An authorized
Gateway reservation attempt on 2026-08-31 found no compatible runner, so no
application protocol call occurred and no charge was reported. The multipart
bounded route is cataloged and fails closed until the public Gateway SDK
supports paid multipart application requests.
