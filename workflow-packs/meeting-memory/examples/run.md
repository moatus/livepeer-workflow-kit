# meeting-memory run examples

The pack is a portable Roboflow `WorkflowImage` graph. Runtime provider choice
stays outside the workflow JSON:

```text
workflow + inputs [+ Livepeer runtime options] = Roboflow outputs
```

## Build, Validate, Run

```bash
livepeer-roboflow build meeting-memory --output workflow.json --json
livepeer-roboflow validate workflow.json --json
livepeer-roboflow run meeting-memory \
  --provider endpoint \
  --input image='"/absolute/path/to/frame.png"' \
  --input video_metadata='{"source":"sample"}' \
  --json
```

Use `gateway_sdk` only with an exact native ceiling:

```bash
livepeer-roboflow run meeting-memory \
  --provider gateway_sdk \
  --max-price-wei 1000000000000000 \
  --input image='"/absolute/path/to/frame.png"' \
  --input video_metadata='{"source":"sample"}' \
  --json
```

## Eject and Edit

```bash
livepeer-roboflow eject meeting-memory --output workflow.json --json
```

The exported JSON is an ordinary Roboflow workflow. Add or replace
image-processing steps as normal Roboflow blocks; keep provider selection,
credentials, signer data, and source capture outside the graph.

## Optional Local Meeting Fixture

The optional live-media application composes a synchronized source above stock
hosts. `windowed` is the default audio mode and uses bounded audio workflow
windows; true streaming audio requires `--audio-mode stream` plus an explicit
reviewed profile.

```bash
livepeer-roboflow-live-media synthetic-av://aligned video.workflow.json \
  --audio-workflow audio.workflow.json \
  --fake-capability-client \
  --validate-only

livepeer-roboflow-live-media synthetic-av://aligned video.workflow.json \
  --audio-workflow audio.workflow.json \
  --fake-capability-client \
  --jsonl-output events.jsonl
```

`--offline-fixture-host` is reserved for deterministic tests. The documented
fixture above uses fake audio capability clients but keeps video on stock
Roboflow `InferencePipeline`.
