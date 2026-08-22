# Highlight Extraction

`highlight-extraction` packages the staged workflow an app needs to turn a
local recording into a short highlight clip:

1. Transcribe media to text and timed chunks.
2. Ask a Gateway chat app for a description, topics, and highlight timecodes.
3. Trim the selected local segment with ffmpeg.

Realtime transcription streams at roughly 1x media duration, so run it in the
background for long recordings and continue building the rest of the app. The
typed single-shot `livepeer_audio_asr@v1` workflow is faster when its app has
live capacity; preflight it first with `doctor --provider gateway_sdk
--network-discovery --gateway-application whisper-large-v3-asr --json`, then
fall back to realtime transcription if no capacity is available.

Validate the shipped workflows:

```bash
livepeer-roboflow validate workflow-packs/highlight-extraction/workflow.json --json
livepeer-roboflow validate workflow-packs/highlight-extraction/transcribe-single-shot.workflow.json --json
livepeer-roboflow validate workflow-packs/highlight-extraction/analyze.workflow.json --json
livepeer-roboflow validate workflow-packs/highlight-extraction/trim.workflow.json --json
```

Run the stages with explicit providers:

```bash
livepeer-roboflow run --workflow workflow-packs/highlight-extraction/workflow.json \
  --provider endpoint \
  --input media_path='"/absolute/path/to/recording.mp4"' \
  --json

livepeer-roboflow run --workflow workflow-packs/highlight-extraction/analyze.workflow.json \
  --provider gateway_sdk \
  --input transcript_text='"<transcript text>"' \
  --timeout-seconds 30 \
  --json

livepeer-roboflow run --workflow workflow-packs/highlight-extraction/trim.workflow.json \
  --input media_path='"/absolute/path/to/recording.mp4"' \
  --input transcript_chunks='[...]' \
  --input selection_text='"12.5-24.0"' \
  --json
```

Read `result.outputs` after each stage. Pass the transcription `chunks` to the
trim stage and pass the analysis `content` as `selection_text` when it includes
the chosen time range.
