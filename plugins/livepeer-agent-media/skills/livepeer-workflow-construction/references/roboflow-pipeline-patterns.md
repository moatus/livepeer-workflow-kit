# Roboflow Pipeline Patterns

Read this when a workflow needs event triggers, temporal analytics, duplicate
suppression, buffering, sinks, or continuous video/audio operation — and to
know which infrastructure stays outside the graph.

This is a curated map, not a catalog. `blocks --json` enumerates the installed
inventory; run `describe-block BLOCK_TYPE --json` for the exact schema of
every block before placing it. Ids below are canonical discriminators, but
presence varies with the installed inference version — the catalog is the
source of truth (`roboflow_core/switch_case@v1`, for example, ships only in
newer inference releases).

## Execution Model: One-Shot vs Pipeline

Stateful stock blocks — trackers, the analytics blocks below, `delta_filter`,
`motion_detection`, the buffers, the cache, and the `rate_limiter` cooldown
clock — keep state in process memory keyed by
`video_metadata.video_identifier`. That state accumulates only in a
long-lived process feeding sequential frames into the same block instances,
such as Roboflow's `InferencePipeline` video loop. On a stateless or
multi-replica one-shot HTTP runtime, successive requests can land on
different processes and the state resets, so these blocks silently degrade.

`livepeer-roboflow run` is a finite one-shot: each invocation executes the
graph once and exits. Use it for finite media (a file, a bounded chunk, a
batch) and for verification. Use `livepeer-roboflow stream` for video sources;
it is the CLI projection of stock Roboflow `InferencePipeline`, which keeps
block instances alive across sequential frames.

## Event Triggers

- `roboflow_core/continue_if@v1` — run a branch only while a query-language
  condition holds; `stop_delay` keeps the branch alive for N seconds after the
  condition goes false, debouncing off-transitions.
- `roboflow_core/delta_filter@v1` — pass downstream only when the watched
  value changes; the stock "fire on change" trigger.
- `roboflow_core/expression@v1` — compute a derived value through case-based
  logic; use it to shape raw outputs into a trigger signal.
- `roboflow_core/switch_case@v1` — multi-way branch routing (newer inference
  releases only; confirm in `blocks --json`).
- `roboflow_core/motion_detection@v1` — classical background-subtraction
  motion events; the cheapest "something happened" trigger.
- `roboflow_core/clip_comparison@v2` — CLIP similarity of text prompts
  against the frame (per-class scores plus max/min); the closest stock
  text-topic trigger. Threshold it with `continue_if`.
- `roboflow_core/detection_event_log@v1` — turn detection changes into
  structured event records.
- Trackers (`roboflow_core/trackers_bytetrack@v1`, `trackers_botsort@v1`,
  `trackers_ocsort@v1`, `trackers_sort@v1`; legacy `byte_tracker@v1`–`@v3`)
  — persistent track ids; the `new_instances` output (detections whose track
  id appears for the first time) is the stock "object entered" trigger.

## Temporal Aggregation and Analytics

All of these need tracked detections and a long-lived process.

- `roboflow_core/data_aggregator@v1` — windowed statistics (sum, avg, max,
  min, count, distinct, value counts) over time- or run-based intervals;
  emits only when the interval closes, then flushes.
- `roboflow_core/time_in_zone@v3` (also `@v1`/`@v2`) — cumulative seconds
  each tracked object spends inside a polygon zone.
- `roboflow_core/line_counter@v2` (also `@v1`) — count tracked objects
  crossing a line.
- `roboflow_core/velocity@v1` — per-object speed estimates.
- `roboflow_core/path_deviation_analytics@v2` (also `@v1`) — distance of a
  tracked path from a reference path.
- `roboflow_core/cache_set@v1` / `cache_get@v1` — in-memory key-value store
  namespaced by video id, for sharing values across steps and frames.

## Duplicate Suppression

- `roboflow_core/rate_limiter@v1` — enforce a cooldown between executions of
  a downstream branch. Put this before expensive Livepeer image calls when
  every frame does not need paid analysis.
- Notification sinks accept `cooldown_seconds` directly — prefer that over a
  separate limiter when throttling a single sink.
- `roboflow_core/delta_filter@v1` — suppress repeats by firing only on
  change.

## Sinks

- `roboflow_core/webhook_sink@v1` — GET/POST/PUT with JSON payload, query
  parameters, form data, or multipart files; the
  `multi_part_encoded_files` + `ConvertImageToJPEG` operation ships frames
  as JPEG parts. Supports `fire_and_forget` and `cooldown_seconds`.
- `roboflow_core/slack_notification@v1`, `email_notification@v2`,
  `twilio_sms_notification@v2` — messaging sinks with `cooldown_seconds`;
  credentials come from workflow-external configuration, never the graph.
- `roboflow_core/s3_sink@v1` — object upload; `local_file_sink@v1` — local
  text/JSON artifact files.

## Buffers, and Their Honest Limits

- `roboflow_core/buffer@v1` — FIFO of the last N values of any kind, newest
  first, optional padding. A value window, not media storage.
- `roboflow_core/image_stack@v1` — rolling stack of recent frames stored as
  JPEG bytes: at most 64 frames, downsampled to fit 1920×1080, quality 75.
  Good for evidence strips and recent-frame context.

Neither is a broadcast clip engine: no seconds-long A/V pre/post-roll, no
container muxing, no audio. Stock `InferencePipeline` injects video frames,
not a live audio track. Media-quality clip extraction and live-audio demux
belong outside the graph, on the agent's copy of the source media.

## The Boundary: What Stays Outside

Public platform page acquisition is handled only by source routing:
direct/native URLs go to core `stream`, finite platform pages can use
`resolve-source --materialize`, and supported combined-rendition live pages
use the optional live-media application. Twitch live is the supported manual
V1 live target; YouTube live pages that expose only separate audio/video
renditions are a documented V1 limitation. That routing is CLI/runtime
context, not workflow JSON.

Rolling broadcast pre/post-roll buffers, authenticated platform access,
RTMP publishers, and clip publication are deliberately outside both stock
Roboflow and portable workflow JSON. They are ordinary adjacent software that
the agent supplies. The graph consumes bounded inputs the agent provides and
emits signals and artifacts the agent publishes.

## Worked Pattern: Topic-Triggered Clips

Agent-side, outside the graph: `livepeer-roboflow-live-media` opens a
supported combined-rendition live page, owns platform resolution and
synchronized A/V ingest, and writes incremental JSONL events. Use Twitch live
for the V1 manual path; YouTube live with separate audio/video renditions is a
documented V1 limitation. Adjacent application code keeps any bounded local
media buffer needed for clipping and receives webhook calls for publication.

Workflow/application event handling:

1. `roboflow_livepeer_blocks/livepeer_audio_transcribe@v1` — paid network
   transcription of bounded audio windows, or the live-media streaming
   transcription capability, produces `text` plus timed `chunks`.
2. `roboflow_livepeer_blocks/livepeer_text_completion@v1` — LLM topic
   trigger over the transcript (or `roboflow_core/clip_comparison@v2` on
   frames for a visual topic).
3. `roboflow_core/continue_if@v1` — continue only on a match.
4. `roboflow_core/delta_filter@v1` + `roboflow_core/rate_limiter@v1` — fire
   once per topic change, at most every N seconds.
5. `roboflow_livepeer_blocks/livepeer_local_media_trim@v1` — cut the local
   bounded media retained by the adjacent application around the matched
   transcript chunks → `clip_path`.
6. `roboflow_core/webhook_sink@v1` — notify the agent's publisher with
   `clip_path` and caption.

Step 4 is stateful: run the loop as one long-lived pipeline process, or hoist
duplicate suppression into the agent loop when invoking one-shot `run` per
chunk. The agent owns ingest, the rolling buffer, and publication; Roboflow
owns the flow; Livepeer blocks do the paid model work.
