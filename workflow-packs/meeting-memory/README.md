# meeting-memory

`meeting-memory` runs a portable Roboflow image workflow with Livepeer visual
understanding:

```text
workflow + inputs [+ Livepeer runtime options] = Roboflow outputs
```

This is a workflow pack, not a capture runtime. The pack uses a portable,
ordinary Roboflow `WorkflowImage` graph. Media source resolution, capture,
audio ingest, signer credentials, provider discovery, runtime recipes, block
registries, and transport implementations stay outside the workflow JSON.

## Pack contents

| File | Purpose |
| --- | --- |
| `pack.yaml` | Inputs, capability requirements, and default input metadata. |
| `workflow.json` | Source-agnostic Roboflow `WorkflowImage` graph. |
| `examples/run.md` | Run, customize, eject, validate, and diagnose examples. |
| `tests/fixtures/meeting-60s/` | Schema-valid golden session outputs. |

The workflow is intentionally small:

```text
$inputs.image
  -> livepeer_image_screen_understanding
       -> visual_result + visual_events + visual_artifacts + usage + status
```

`video_metadata` is passed through. There are no in-graph VDO, RTMP, capture,
or audio source blocks.

## Optional meeting composition

Use `livepeer-roboflow-live-media` when one synchronized local media source
should drive stock video execution plus audio processing. That command is an
optional application above the core hosts:

```text
source -> optional live-media app
  -> stock InferencePipeline for video
  -> stock ExecutionEngine windows or explicit streaming profile for audio
```

`windowed` audio is the default. `stream` is an explicit opt-in profile and
must validate before source or provider work.

## Run

Pass ordinary workflow input values and select the Livepeer provider as a
runtime option:

```bash
livepeer-roboflow run meeting-memory \
  --provider endpoint \
  --input image='"/absolute/path/to/frame.png"' \
  --input video_metadata='{"source":"sample"}' \
  --json
```

Use `gateway_sdk` when Gateway credentials are configured; add
`--max-price-wei` only when the caller wants a hard cumulative spend ceiling.

## Capabilities and outputs

Required capabilities:

- `vision.screen_understanding` (`^1.0`, HTTP)

## Validate and diagnose

```bash
# Static, no network.
livepeer-roboflow validate meeting-memory

# Remote-capability preflight.
livepeer-roboflow doctor meeting-memory --provider endpoint

# Export ordinary editable Roboflow JSON.
livepeer-roboflow eject meeting-memory --output workflow.json
```

The optional stock Roboflow dependency is bounded to `inference>=1.3,<2`. Version 1.3.5
and the kit's Python floor yield a Python 3.11–3.12 overlap; use Python 3.12
for the stock-pipeline validation path.
Authoritative vanilla proof installs that distribution and runs outside every
Roboflow checkout, with no reference checkout on `PYTHONPATH`. No Roboflow fork
or reference checkout is edited for this proof. The
`references/roboflow-inference` tree is read-only and compatibility-only;
editing or importing it never counts as the installed-stock/full proof.
