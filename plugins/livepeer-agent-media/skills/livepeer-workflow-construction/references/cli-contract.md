# CLI Contract

Use the installed `livepeer-roboflow` entrypoint. Add `--json` to every
agent-driven command and read the `result` object from the envelope.

## Envelope

Finite commands return one JSON document:

```json
{
  "schema_version": "livepeer.cli.v1",
  "command": "run",
  "ok": true,
  "result": {},
  "error": null
}
```

Exit code `0` means success, `1` means an operational failure represented by
the envelope, and `2` means usage error. Output is recursively redacted for
configured secrets.

Read command data from `result`; it is the authoritative payload. During the
v1 transition, some `result` fields may also appear at top level for older
callers. Failures keep `error` as a scalar string and add top-level
`error_code` when the product has a stable safe code for the failure.

## Discovery

```bash
livepeer-roboflow blocks --json
livepeer-roboflow describe-block BLOCK_TYPE --json
```

Parse `blocks` and `search` through their result envelopes:

```python
import json, subprocess
doc = json.loads(subprocess.check_output(["livepeer-roboflow", "blocks", "--json"]))
blocks = doc["result"]["blocks"]
doc = json.loads(subprocess.check_output(["livepeer-roboflow", "search", "--offline", "--json"]))
items = doc["result"]["items"]
print([b["discriminator"] for b in blocks], [i["offering_id"] for i in items])
```

`blocks` emits the generated installed Roboflow block catalog. Use
`describe-block` for the exact input schema, defaults, output schema,
canonical discriminator, aliases, and Livepeer executability fields for a
selected block. `doctor --json` reports global runtime diagnostics
(binaries, ingest, provider auth, capabilities).

## Authoring

```bash
livepeer-roboflow build SOURCE --output workflow.json --json
livepeer-roboflow validate workflow.json --json
```

`SOURCE` may be a golden ID, pack ID, or workflow JSON path accepted by the
installed resource index. `validate` is static and does not require provider
credentials, provider choice, runtime limits, or network access.

Useful resource helpers:

```bash
livepeer-roboflow list --json
livepeer-roboflow eject PACK --output workflow.json --json
```

Available workflow packs include `meeting-memory`, `auto-clipper`, and
`highlight-extraction` for staged transcript analysis and local highlight
trimming.

When running from an app directory outside the kit repo, load the kit env file
explicitly without overriding already-set process variables:

```bash
livepeer-roboflow blocks --env-file /path/to/livepeer-workflow-kit/.env --json
LIVEPEER_ENV_FILE=/path/to/livepeer-workflow-kit/.env livepeer-roboflow blocks --json
```

## Execution

Native-only workflow:

```bash
livepeer-roboflow run --workflow workflow.json --json
```

Workflow containing Livepeer blocks:

```bash
livepeer-roboflow run --workflow workflow.json --input prompt='"Reply with OK."' --provider endpoint --json
livepeer-roboflow run --workflow workflow.json --input prompt='"Reply with OK."' --provider gateway_sdk --timeout-seconds 5 --json
```

Pack execution uses the same workflow executor after resolving the pack:

```bash
livepeer-roboflow run PACK --provider endpoint --json
```

`--input` is repeatable and uses `KEY=JSON_VALUE`. When Livepeer blocks are
present, `--provider` must be `endpoint` or `gateway_sdk`; `gateway_sdk`
accepts optional `--max-price-wei` to hard-cap spend and, with explicit
launcher authorization, `--allow-unpriced-gateway-spend` (contract in
`references/provider-capabilities.md`).

Video source through stock Roboflow `InferencePipeline`:

```bash
livepeer-roboflow stream --workflow workflow.json --source SOURCE --json
livepeer-roboflow stream --workflow workflow.json --source SOURCE --input label='"demo"' --max-fps 5 --json
livepeer-roboflow stream --workflow workflow.json --source SOURCE --provider endpoint --operation-timeout-seconds 5 --json
livepeer-roboflow stream --workflow workflow.json --source SOURCE --provider gateway_sdk --max-price-wei POSITIVE_INTEGER --operation-timeout-seconds 5 --json
```

`stream --json` emits JSON Lines, not one terminal envelope. Each line is a
`livepeer.cli.event.v1` object with `record_type: "prediction"`, `"summary"`,
or `"error"`. Read the complete Roboflow output from each prediction record's
`prediction` field and stop on the summary record. Records are emitted as
callbacks arrive; when a command writes JSONL to a file, file order is
callback arrival order while returned summaries may normalize accumulated
results. Stock gates or rate
limiters can still emit prediction records for skipped frames; declared
outputs from skipped branches may be `null` and should be treated as
gated/skipped frames rather than terminal failures.

Source preflight and platform materialization:

```bash
livepeer-roboflow resolve-source SOURCE --preflight-only --json
livepeer-roboflow resolve-source "https://www.youtube.com/watch?v=VIDEO_ID" --materialize --max-download-bytes 500000000 --max-duration-seconds 600 --json
```

Use `resolve-source --materialize` only for finite platform pages, then pass
`result.plan.video_uri` to `run` or `stream`. Direct HLS, file, RTSP, RTMP,
and direct HTTP media sources do not require materialization. Supported
combined-rendition live platform pages are consumed by the optional live-media
command, which writes and flushes JSONL events as callbacks arrive. Twitch
live is the supported manual V1 live target; YouTube live pages that expose
only separate audio/video renditions are a documented V1 limitation:

```bash
livepeer-roboflow-live-media https://www.twitch.tv/CHANNEL video.workflow.json --audio-mode stream --audio-profile PROFILE --audio-capability CAPABILITY --jsonl-output events.jsonl
```

Source failures use stable `error_code` and `suggested_fix`; recognized
platform pages without the extra report `source_resolver_unavailable` with
`Install the platform extra: roboflow-livepeer-blocks[platform]`.

## Run Result

A successful workflow run returns fields like:

```json
{
  "schema_version": "livepeer.cli.v1",
  "command": "run",
  "ok": true,
  "result": {
    "workflow": "workflow.json",
    "provider": null,
    "state": "completed",
    "outputs": [
      {
        "message": "native-ok"
      }
    ],
    "contains_livepeer_blocks": false,
    "workflow_sha256": "..."
  },
  "error": null
}
```

Read workflow values from `result.outputs`. When a Livepeer block returns
provider details, they are nested under that block's declared output values.

## Direct Tasks

For a single input and one capability result, direct helpers are available:

```bash
livepeer-roboflow transcribe AUDIO --provider endpoint --json
livepeer-roboflow analyze IMAGE --provider endpoint --json
```

Prefer reusable workflow JSON when combining blocks, selectors, branching, or
repeatable runs.
