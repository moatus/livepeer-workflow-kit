# Corrective Agent Experience Report

## Scope

Fresh-agent validation of the installed Livepeer workflow kit using the product-facing workflow skill and CLI surfaces only. I did not inspect repository planning/spec/history docs, decisions, implementation source, prior reports, or `.env`/credentials.

Recording:

`/home/mav/repos/livepeer/livepeer-workflow-kit/Why I Dont Make Fun Of Python.mp3`

## Commands Used

Secrets were not included in command arguments or output. Product commands were run with:

`PYTHONPATH=/home/mav/repos/livepeer/livepeer-python-gateway/src`

Discovery and schema commands:

```bash
livepeer-roboflow --help
livepeer-roboflow blocks --json
livepeer-roboflow list --json
livepeer-roboflow describe-block roboflow_livepeer_blocks/livepeer_audio_transcribe@v1 --json
livepeer-roboflow describe-block roboflow_livepeer_blocks/livepeer_local_media_trim@v1 --json
livepeer-roboflow describe-block roboflow_livepeer_blocks/livepeer_text_completion@v1 --json
livepeer-roboflow build auto-clipper-context --output artifacts/agent-corrective/auto-clipper-context.built.json --json
```

Validation:

```bash
livepeer-roboflow validate artifacts/agent-corrective/python-highlight-workflow.json \
  --provider gateway_sdk \
  --max-price-wei 100000000000000 \
  --timeout-seconds 120 \
  --input audio_path='"/home/mav/repos/livepeer/livepeer-workflow-kit/Why I Dont Make Fun Of Python.mp3"' \
  --input selection_text='"Python"' \
  --input output_dir='"artifacts/agent-corrective/highlight"' \
  --json
```

Single live execution:

```bash
timeout 240s livepeer-roboflow run \
  --workflow artifacts/agent-corrective/python-highlight-workflow.json \
  --provider gateway_sdk \
  --max-price-wei 100000000000000 \
  --timeout-seconds 180 \
  --input audio_path='"/home/mav/repos/livepeer/livepeer-workflow-kit/Why I Dont Make Fun Of Python.mp3"' \
  --input selection_text='"Python"' \
  --input output_dir='"artifacts/agent-corrective/highlight"' \
  --json
```

Output inspection:

```bash
jq '.result | {state, provider, workflow, workflow_sha256, inputs_sha256, outputs: [.outputs[0] | {clip_path, clip_start_seconds, clip_end_seconds, clip_duration_seconds, caption, selection_reason, cost: .transcription_result.provider_metadata.cost, request_bounds: .transcription_result.provider_metadata.request_bounds, response_sha256: .transcription_result.provider_metadata.response_sha256, usage: .transcription_result.usage}]}' artifacts/agent-corrective/run-envelope.json
ffprobe -hide_banner -loglevel error -show_entries format=duration,size -of json artifacts/agent-corrective/highlight/Why_I_Dont_Make_Fun_Of_Python_3250_8150_8fe68debf578.mp3
```

## Workflow

Workflow path:

`artifacts/agent-corrective/python-highlight-workflow.json`

Workflow hash from run envelope:

`35c3ca6e30df690dbc29109de7a410091d9a54a60714ff93355dee4fcad80ccd`

Inputs hash from run envelope:

`94f70d172b3de9f76af51ae607efc6dd5f46adc709d167664062314c37527bb8`

Blocks used:

- `roboflow_livepeer_blocks/livepeer_audio_transcribe@v1`
- `roboflow_livepeer_blocks/livepeer_local_media_trim@v1`

Validation result:

`ok: true`; check `public_workflow_contract` passed.

## Outputs

Run envelope:

`artifacts/agent-corrective/run-envelope.json`

Highlight clip:

`artifacts/agent-corrective/highlight/Why_I_Dont_Make_Fun_Of_Python_3250_8150_8fe68debf578.mp3`

Clip metadata:

- Start: `3.25`
- End: `8.15`
- Duration from workflow: `4.9`
- Duration from `ffprobe`: `4.911020`
- Size: `58847` bytes
- Caption: `The reason why I don't make fun of Python.`
- Selection reason: `selection_text_overlap`

## Transcription Summary

The speaker explains that they avoid making fun of Python because Python users tend to treat it pragmatically as a useful but incomplete tool. The contrast is with TypeScript/JavaScript users, who the speaker says often want TypeScript adopted everywhere. The recording then discusses TypeScript's dependence on `any` and `unknown`, the strength and weirdness of the TypeScript ecosystem, and ends by calling the JavaScript ecosystem a complete disaster.

The selected highlight is the title phrase from the transcript: `The reason why I don't make fun of Python.`

## Cost And Authorization Metadata

Provider:

`gateway_sdk`

Gateway transcription request metadata:

- Capability: `openai:audio-transcriptions`
- Offering: `whisper-large-v3`
- Response format: `json`
- Sample rate: `16000`
- Channels: `1`
- Chunk size: `10.0` seconds
- Usage: `2619212` PCM bytes
- Response SHA-256: `090aec5083bd2f54e3dac9e1dc5af7b2ce62ad9219eb0234967e253c4153b125`

Cost metadata:

- Authorized native spend: `1912515931040` wei
- Paid native spend: `unknown`
- USD spend: `unknown`

No credential values were inspected, printed, copied, or saved.

## Max-Price Ceiling

Requested ceiling:

`100000000000000` wei

The CLI accepted the run with `--max-price-wei 100000000000000`; it did not reject the ceiling or report that SDK spend controls were unavailable. The reported authorized amount, `1912515931040` wei, was below the requested ceiling. The run output did not include an explicit boolean such as `max_price_enforced: true`.

## What Was Easy

- The workflow skill gave a clear normal loop: discover, describe, author, validate, run, inspect `result.outputs`.
- `blocks --json` made the Livepeer-origin transcription and local trim blocks easy to identify.
- `describe-block` provided enough input and output schema detail to author the workflow without reading source.
- `validate` caught workflow-contract issues statically and did not require network or credentials.
- The trim block produced a usable clip and caption directly from transcript chunks.

## Where I Got Stuck

- The block catalog output was very large, so locating the relevant blocks required filtering mentally from a long JSON response.
- There was no direct "make me a clipped highlight from this audio" shipped workflow that used audio transcription plus local trim, so I had to compose the workflow manually.
- The run command returns one final JSON envelope and no progress events, so during a roughly 90 second run there was no visible progress.

## Helpful Or Misleading Errors

No product error occurred. The validation and run both returned `ok: true`.

One minor ambiguity: the run help says `--max-price-wei` is enforced when SDK spend controls are available, but the successful run envelope did not explicitly state that the ceiling was enforced. It only exposed the resulting authorized wei.

## Wished-For Product Improvements

- Add a compact catalog/filter option, for example `blocks --origin livepeer --task transcribe --json`.
- Add a shipped audio highlight workflow that wires transcription to local media trim.
- Add progress events or periodic status for long `run` calls.
- Include explicit spend-control fields in the run envelope, such as requested max price, whether it was enforced, and final authorized versus paid totals.
- Include artifact checksum metadata for local trim outputs.
