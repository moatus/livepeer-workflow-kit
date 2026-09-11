# Spec 007 Phase 7 Manual Public-Platform Verification

Date: 2026-08-31

Status: final Twitch-only rerun completed after fake persistent-stream parity
fixer `19a60b24-ef3b-43e2-9d2e-f3280f48b6f1`. The YouTube VOD path passed
through bounded materialization and the stock host. YouTube live is accepted
as a fail-closed V1 limitation when only separate audio/video live renditions
are available. Twitch live now demonstrates platform live resolution,
incremental JSONL, stock visual predictions, fake persistent transcript
events, and an intentional bounded stop.

All public-platform calls were explicit manual checks against caller-owned
public page URLs. Raw stdout, stderr, and JSONL files stayed under `/tmp` and
were not committed.

## Inputs

- YouTube VOD page: `https://www.youtube.com/watch?v=MfX24FWGgHw&pp=ygUOcHJpbWFnZW4gc3Rvcnk%3D`
- YouTube live page: `https://www.youtube.com/watch?v=GiZwDyv5y_I`
- Twitch live page: `https://www.twitch.tv/bridgemindai`
- Platform import target: `/tmp/lwk-spec007-platform-target-20260901-bound`
- Moatus plugin source path:
  `/home/mav/repos/livepeer/livepeer-workflow-kit/extensions/moatus-workflows-plugin/src`
- Raw output directory for rerun:
  `/tmp/livepeer-spec007-platform-manual-HrnNgdRe`
- Raw output directory for final Twitch-only rerun:
  `/tmp/livepeer-spec007-platform-manual-mmzjM2sP`

Every relevant command used:

```bash
PYTHONPATH="/tmp/lwk-spec007-platform-target-20260901-bound:/home/mav/repos/livepeer/livepeer-workflow-kit:/home/mav/repos/livepeer/livepeer-workflow-kit/extensions/moatus-workflows-plugin/src${PYTHONPATH:+:$PYTHONPATH}" \
WORKFLOWS_PLUGINS=moatus_workflows_plugin
```

Observed import/runtime prerequisite check:

- `yt_dlp_importable=yes`, `yt-dlp_version=2026.8.19`
- `websockets_importable=yes`, runtime and package versions both `15.0.1`
- `av_importable=yes`, `av_version=14.2.0`
- `moatus_workflows_plugin_importable=yes`
- Capability discovery contained `audio.diarized_transcription.stream`

`ffmpeg` and `ffprobe` were available at `/usr/bin/ffmpeg` and
`/usr/bin/ffprobe`.

## Rerun Command Shapes

```bash
python3 -m livepeer_roboflow validate \
  example-workflows/stock-pipeline-frame-history.json \
  --json

python3 -m livepeer_roboflow capabilities --json

python3 -m livepeer_roboflow resolve-source "$YOUTUBE_VOD_URL" \
  --preflight-only \
  --json

python3 -m livepeer_roboflow resolve-source "$YOUTUBE_VOD_URL" \
  --materialize \
  --session-dir "$RAW_DIR/source-resolution" \
  --session-id spec007_youtube_vod \
  --max-download-bytes 500000000 \
  --max-duration-seconds 600 \
  --json

python3 -m livepeer_roboflow stream \
  --workflow example-workflows/stock-pipeline-frame-history.json \
  --source "$MATERIALIZED_VOD_FILE" \
  --json

timeout --signal=INT --kill-after=10s 75s \
  python3 -m livepeer_roboflow_live_media.cli "$YOUTUBE_LIVE_URL" \
    example-workflows/stock-pipeline-frame-history.json \
    --audio-mode stream \
    --fake-capability-client \
    --operation-timeout-seconds 10 \
    --stream-operation-timeout-seconds 3 \
    --jsonl-output "$RAW_DIR/youtube-live-stream-events.jsonl"

timeout --signal=INT --kill-after=10s 75s \
  python3 -m livepeer_roboflow_live_media.cli "$TWITCH_LIVE_URL" \
    example-workflows/stock-pipeline-frame-history.json \
    --audio-mode stream \
    --fake-capability-client \
    --operation-timeout-seconds 10 \
    --stream-operation-timeout-seconds 3 \
    --jsonl-output "$RAW_DIR/twitch-live-stream-events.jsonl"
```

No fallback/windowed run was needed for the rerun.

## Sanitized Results

Stock workflow validation:

- Status: `0`
- JSON envelope: `ok=true`, `command=validate`
- Workflow: `example-workflows/stock-pipeline-frame-history.json`

Streaming-profile prerequisite:

- Capability command status: `0`
- `audio.diarized_transcription.stream` was present in the capability
  discovery output under the Moatus plugin environment.

YouTube VOD finite materialization:

- Preflight status: `0`
- Preflight result: `ok=true`
- Selected adapter: `platform-url`
- Materialize status: `0`
- Materialize result: `ok=true`
- Plan adapter: `platform-url`
- Platform mode: `finite`
- Selected platform: `youtube`
- Selected public-safe candidate metadata: protocol `https`, container `mp4`,
  width `1920`, height `1080`, `has_video=true`, `has_audio=false`
- Retained artifact path shape: local `/tmp` file
- Stock host follow-up: ran
- Stock stream status: `0`
- Stock stream JSONL: `6544` prediction records and `1` summary record,
  `0` non-JSON lines

YouTube live through documented stream mode:

- Command status: `2`
- Validation JSON before execution: `ok=true`, audio style
  `persistent_capability_stream`, video host `stock_inference_pipeline`
- JSONL event count: `1`
- JSONL first event type: `media.error`
- Stable event error code: `source_no_compatible_rendition`
- Sanitized terminal error: source has no compatible synchronized audio/video
  rendition
- Outcome: accepted as a fail-closed V1 limitation, supported by reviewer
  census. Spec 007 V1 accepts only one combined/muxed live rendition and does
  not join separate live audio/video renditions. Future support requires a
  focused amendment before considering Streamlink, owned A/V muxing, or a
  video-only live path.

Twitch live through documented stream mode:

- Command status: `2`
- Validation JSON before execution: `ok=true`, audio style
  `persistent_capability_stream`, video host `stock_inference_pipeline`
- JSONL event count: `1`
- JSONL first event type: `media.started`
- JSONL first event payload shape: adapter id, audio/video presence, sanitized
  platform resolution metadata, source status sequence, and caller source
  identity
- Sanitized terminal error: runtime does not expose a persistent streaming
  capability entrypoint
- Outcome: platform live resolution opened far enough to emit incremental
  JSONL before termination, but the credential-free fake runtime could not
  execute the persistent streaming audio entrypoint. Pending rerun after fake
  runtime parity is fixed.

## Final Twitch-Only Rerun

The final Twitch-only rerun used the same caller-owned Twitch page URL and the
same Moatus plugin environment prefix. No YouTube command was rerun.

Command shapes:

```bash
python3 -m livepeer_roboflow resolve-source "$TWITCH_LIVE_URL" \
  --preflight-only \
  --json

python3 -m livepeer_roboflow_live_media.cli "$TWITCH_LIVE_URL" \
  example-workflows/stock-pipeline-frame-history.json \
  --audio-mode stream \
  --fake-capability-client \
  --operation-timeout-seconds 10 \
  --stream-operation-timeout-seconds 3 \
  --jsonl-output "$RAW_DIR/twitch-live-stream-events.jsonl"
```

Twitch preflight:

- Status: `0`
- JSON envelope: `ok=true`, `command=resolve-source`
- Selected adapter: `platform-url`
- Stable error code: none

Twitch live stream-mode execution:

- Status: `143` after intentional bounded stop
- Observation: required event set appeared at second `13` while the
  live-media process was still running
- Validation/stdout note: live command stdout did not complete a terminal JSON
  document because the command was intentionally stopped after evidence was
  observed
- JSONL event count: `13378`
- JSONL event census: `media.started=1`, `visual.prediction=3236`,
  `transcript.segment=10141`
- First event type: `media.started`
- First event payload shape: adapter id, audio/video presence, sanitized
  platform resolution metadata, source status sequence, and caller source
  identity
- Transcript event payload shape: provider and text
- Stop behavior: scripted interrupt did not end the child promptly; direct
  child was then terminated to enforce the manual bound

Outcome: Twitch live now satisfies the remaining Phase 7 supported
combined-rendition live target evidence. JSONL was observable before
termination, and the credential-free fake persistent stream path produced
transcript events beside stock visual predictions.

## Sensitive-Marker Scan

Raw output scan covered `*.stdout`, `*.stderr`, `*.json`, and `*.jsonl` under
`/tmp/livepeer-spec007-platform-manual-HrnNgdRe`.

- Platform command outputs and live JSONL files: `0` marker-hit files
- Capability discovery helper output: `1` marker-hit file, caused by public
  schema field naming in that helper output
- Sanitized artifact scan: `0` marker-hit files
- Final Twitch-only raw output scan under
  `/tmp/livepeer-spec007-platform-manual-mmzjM2sP`: `7` files scanned,
  `0` marker-hit files, `0` total marker hits

No signed media URL, query credential, private HTTP request metadata, backend
raw response, credential, source policy, or secret was committed.

## Public-Test Boundary

No automated public-platform test was added or run. All YouTube and Twitch
network calls in this file were explicit manual commands, and `references/`
was not edited.

## Acceptance Status

M7 is ready for final reviewer acceptance.

- The finite YouTube VOD requirement passed.
- YouTube live fail-closed with `source_no_compatible_rendition` and is a
  documented V1 limitation for separate-rendition live pages.
- Twitch live passed the remaining supported combined-rendition live evidence:
  source preflight selected `platform-url`, stream-mode live-media started,
  JSONL flushed before termination, stock visual predictions were present,
  fake persistent transcript events were present, and the run ended by
  intentional bounded stop.
