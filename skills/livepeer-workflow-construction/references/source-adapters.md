# Source Input Handling

Read this only when a user supplies media whose path or URI must be checked or
normalized before a workflow input or direct helper call.

## Prefer Simple Sources

Use local files, `file://` URIs, HTTP(S), HLS, RTSP, or RTMP pull URLs when
they are already available to the agent. Pass the resulting path or URI as a
normal workflow input or direct helper argument.

## Resolve When Needed

When the source syntax needs product-owned normalization, run:

```bash
livepeer-roboflow resolve-source SOURCE --json
```

Use the returned normalized source and structured actions. Do not invent
internal playback URLs or move capture into a Roboflow block.
When the target is a video workflow, pass the normalized path or URI directly
to `livepeer-roboflow stream --workflow WORKFLOW.json --source NORMALIZED --json`.

## Live Capture

Browser, screen, microphone, device, or listener setup may require host
permissions or an external publisher. Ask for the specific external action
reported by the command and use a bounded run once the source is ready.

Never start model containers for source handling.
