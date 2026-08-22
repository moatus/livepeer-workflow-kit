# Run Highlight Extraction

Use explicit workflow paths for each stage so provider choice stays outside
the workflow JSON.

```bash
livepeer-roboflow validate workflow-packs/highlight-extraction/workflow.json --json
livepeer-roboflow run --workflow workflow-packs/highlight-extraction/workflow.json \
  --provider endpoint \
  --input media_path='"/absolute/path/to/recording.mp4"' \
  --json
```

For faster transcription, preflight the typed single-shot app and use it only
when live capacity is available:

```bash
livepeer-roboflow doctor \
  --provider gateway_sdk \
  --network-discovery \
  --gateway-application whisper-large-v3-asr \
  --json
livepeer-roboflow run --workflow workflow-packs/highlight-extraction/transcribe-single-shot.workflow.json \
  --provider gateway_sdk \
  --input media_path='"/absolute/path/to/recording.mp4"' \
  --json
```

Analyze the transcript, then trim the chosen range:

```bash
livepeer-roboflow run --workflow workflow-packs/highlight-extraction/analyze.workflow.json \
  --provider gateway_sdk \
  --input transcript_text='"<transcript text>"' \
  --json
livepeer-roboflow run --workflow workflow-packs/highlight-extraction/trim.workflow.json \
  --input media_path='"/absolute/path/to/recording.mp4"' \
  --input transcript_chunks='[...]' \
  --input selection_text='"12.5-24.0"' \
  --json
```
