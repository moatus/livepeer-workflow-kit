# Run Auto-Clipper

Build the portable workflow, validate it, and run it with finite inputs:

```bash
livepeer-roboflow build auto-clipper --output workflow.json --json
livepeer-roboflow validate workflow.json --json
livepeer-roboflow run auto-clipper \
  --provider endpoint \
  --input image='"/absolute/path/to/frame.png"' \
  --input video_metadata='{"source":"sample"}' \
  --json
```

Use `stream --workflow workflow.json --source ./recording.mp4 --json` when the
workflow should process video frames through stock Roboflow `InferencePipeline`.
Review any downstream clips or publishing manifest outside the workflow, then
obtain explicit approval before posting anything to an external service.
