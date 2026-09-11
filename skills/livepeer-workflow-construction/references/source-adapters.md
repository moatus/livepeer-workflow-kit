# Source Input Handling

Read this only when a user supplies media whose path or URI must be checked or
normalized before a workflow input or direct helper call.

## Route By Source Form

Use local files, `file://` URIs, HTTP(S), HLS, RTSP, or RTMP pull URLs when
they are already available to the agent. Pass the resulting path or URI as a
normal workflow input or direct helper argument. For video workflows over a
direct HLS URL, call core `stream` directly:

```bash
livepeer-roboflow stream --workflow video.workflow.json --source https://media.example/live/index.m3u8 --json
```

For a finite platform page, such as a public YouTube VOD page, explicitly
materialize one bounded local file and then use a stock host. Read the local
artifact path from `result.plan.video_uri`:

```bash
livepeer-roboflow resolve-source "https://www.youtube.com/watch?v=VIDEO_ID" --materialize --max-download-bytes 500000000 --max-duration-seconds 600 --json
livepeer-roboflow stream --workflow video.workflow.json --source /path/from/result/plan/video_uri --json
```

For a supported live platform page, use the optional live-media application.
Live resolved URLs and private request headers are not transferable product
output. V1 requires one combined audio/video live rendition: Twitch live is
the supported manual live target, while YouTube live pages that expose only
separate audio/video renditions are a documented V1 limitation. JSONL event
files are written and flushed as callbacks arrive, so readers can observe
events before an unbounded source terminates:

```bash
livepeer-roboflow-live-media https://www.twitch.tv/CHANNEL video.workflow.json --audio-mode stream --audio-profile PROFILE --audio-capability CAPABILITY --jsonl-output events.jsonl
```

## Resolve When Needed

When the source syntax needs product-owned normalization, run:

```bash
livepeer-roboflow resolve-source SOURCE --preflight-only --json
```

Use the returned normalized source, `result.plan`, `error_code`, and
`suggested_fix`. Do not invent internal playback URLs or move capture into a
Roboflow block. If `source_resolver_unavailable` is reported for YouTube or
Twitch, install the exact action from `suggested_fix`, for example
`Install the platform extra: roboflow-livepeer-blocks[platform]`.

## Workflow Boundary

Workflow JSON must not contain source policy, acquisition mode, platform
names, resolver options, credentials, cookies, private headers, resolved URLs,
provider or account selection, budgets, sessions, or evidence fields.
Keep those in runtime/context/CLI configuration and sanitized command output.

## Live Capture

Browser, screen, microphone, device, or listener setup may require host
permissions or an external publisher. Ask for the specific external action
reported by the command and use a bounded run once the source is ready.

Never start model containers for source handling.
