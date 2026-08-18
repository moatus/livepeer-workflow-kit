# Auto-Clipper

Auto-Clipper is a portable workflow pack that analyzes one image input for
clip-context signals through the shared Livepeer vision capability.

The portable workflow is an ordinary stock-Roboflow image-input graph. Source
capture, recording URLs, audio transcription, rendering, publishing, budgets,
and credentials stay outside the workflow JSON.

Run it through the installed product surface:

```bash
livepeer-roboflow build auto-clipper --output workflow.json --json
livepeer-roboflow validate workflow.json --json
livepeer-roboflow run auto-clipper \
  --provider endpoint \
  --input image='"/absolute/path/to/frame.png"' \
  --input video_metadata='{"source":"sample"}' \
  --json
```

External publishing is never automatic; it requires explicit human approval
outside the workflow.
