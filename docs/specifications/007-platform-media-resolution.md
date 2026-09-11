# Platform Media Resolution Specification

Status: Adopted — authorized by Decision 032 — Platform Media Resolution
(2026-08-25)
Builds on: Specification 003 (stock InferencePipeline) and Specification 005
(synchronized media ingress)
Scope: optional resolution of public platform page URLs into existing direct
or synchronized media paths, using `yt-dlp` as the V1 resolver

## 1. Purpose

Allow a user or agent to supply a public media page URL, such as a YouTube
video or Twitch channel, where the kit currently requires a local file or a
direct media URL.

The kit resolves the page into media that its existing hosts can consume:

```text
platform page URL
  -> existing SourceAdapterRegistry
       -> one optional PlatformUrlAdapter
            -> yt-dlp resolution
            -> finite local file or live combined stream
       -> existing file or synchronized-media path
            -> video -> stock Roboflow InferencePipeline
            -> audio -> bounded workflow or streaming capability session
```

Resolution is source acquisition. It is not a Roboflow workflow block, a
Livepeer capability, a third workflow host, or a second media runtime.
Roboflow continues to own video workflow execution after media is available.

The product owns a small stable adapter contract and delegates volatile
site-specific extraction to `yt-dlp`. It does not reimplement platform
extractors.

## 2. Product Invariants

1. `SourceAdapterRegistry` remains the only public source registry.
2. Core `livepeer-roboflow run` and `livepeer-roboflow stream` retain their
   stock Roboflow behavior and do not resolve platform pages.
3. Direct file, HLS, HTTP-media, RTSP, RTMP, device, and listener sources keep
   their existing path and do not require `yt-dlp`.
4. Platform resolution is enabled only by the optional ingest/live-media
   application or an explicit `resolve-source` operation.
5. Workflow JSON never contains a platform name, resolver, acquisition mode,
   rendition policy, credential, cookie, source lifecycle option, or resolved
   URL.
6. One external source is opened once for synchronized A/V. Video and audio
   consumers do not independently reopen it.
7. Resolved signed URLs and request headers remain private process state and
   never appear in CLI output, events, errors, hashes, or persisted plans.
8. The base installation and native/direct workflows behave identically when
   the optional platform extra is installed or absent.
9. Platform resolution does not select a workflow, model, provider,
   transcription mode, highlight policy, recorder, or publisher.
10. Implementation uses the existing media contracts and optional application;
    it adds no daemon, durable source-session store, or alternate runtime.

## 3. Integrated User and Agent Experience

The source form determines the smallest honest path.

### 3.1 Direct media remains direct

An already-decodable source continues to use the core command:

```bash
livepeer-roboflow stream \
  --workflow video.workflow.json \
  --source https://media.example/live/index.m3u8 \
  --json
```

No source registry, synchronized demux, platform resolver, or optional
dependency is inserted into this video-only path.

### 3.2 Finite platform media

For a finite platform page, the optional resolver materializes one bounded
local file. That file then uses an existing host:

```text
page URL -> resolve-source --materialize -> local file -> run or stream
```

The agent may instead pass the page directly to the optional live-media
application when synchronized audio and video are required. The application
performs the same materialization internally before opening the existing file-
backed media path.

### 3.3 Live platform media

For a supported live page, the optional live-media application resolves and
consumes the source in one process:

```bash
livepeer-roboflow-live-media \
  https://www.twitch.tv/CHANNEL \
  video.workflow.json \
  --audio-mode stream \
  --audio-profile PROFILE \
  --audio-capability CAPABILITY \
  --jsonl-output events.jsonl
```

The live result is not a transferable signed URL. Resolution, media open,
Roboflow video execution, audio consumption, and cleanup share one lifecycle.

For an unbounded live source, the application forwards its existing
`on_event` callback to the CLI sink. JSONL is written and flushed as each event
arrives; it is not accumulated until the source ends. This is an application
output requirement, not resolver behavior, and it does not add another event
schema or transport.

### 3.4 Discovery and recovery

`resolve-source SOURCE --preflight-only --json` remains the first diagnostic.
For a recognized platform page without the optional dependency, it returns:

```json
{
  "ok": false,
  "error_code": "source_resolver_unavailable",
  "suggested_fix": "Install the platform extra: roboflow-livepeer-blocks[platform]"
}
```

Unsupported pages return `source_unsupported`; they are not passed to a
generic extractor and are not falsely reported as direct media.

The workflow-construction skill must teach this routing without requiring an
agent to know `yt-dlp`, inspect a source checkout, invent a playback URL, or
put source policy into workflow JSON.

## 4. Package and Dependency Boundary

### 4.1 One platform adapter in the existing registry

Core ingest adds one `PlatformUrlAdapter`, registered in
`default_registry()` in this exact order:

1. existing scheme-specific and local adapters (`device`, file, HLS, RTSP,
   RTMP, and managed/listener schemes as applicable);
2. `PlatformUrlAdapter`;
3. the generic `HttpAdapter`.

Registry list order, not the existing informational `tier` field, determines
precedence. No second resolver registry or special sort is added.

`PlatformUrlAdapter.matches(uri)` is offline. When `yt-dlp` is installed it
uses documented extractor URL matching while excluding its generic/catch-all
extractor. When the optional package is absent, a small built-in matcher for
the explicitly documented V1 targets (YouTube and Twitch) permits preflight to
return the exact install action. Other HTTP(S) inputs continue to the generic
HTTP adapter.

The generic HTTP adapter is not changed into a page sniffer. Existing direct
HTTP behavior remains unchanged.

### 4.2 Module ownership

The adapter and its backend live under the core ingest package, for example:

```text
livepeer_roboflow/ingest/platform/
  adapter.py
  models.py
  yt_dlp_backend.py
```

Imports of `yt_dlp` are lazy and confined to the backend module. Core workflow,
block, runtime, provider, capability, and CLI execution modules do not import
the backend directly. The core never imports the optional live-media
application.

The adapter is always registered. With the extra absent it reports unavailable
through normal source preflight and doctor results rather than raising an
import error.

### 4.3 Optional runtime dependency

The first runtime extra is named `platform` and contains a reviewed, tested
`yt-dlp` version plus explicitly required support dependencies.

Requirements:

- the base install keeps direct source support;
- the product never self-updates `yt-dlp`;
- backend upgrades are explicit dependency changes with compatibility tests;
- `doctor` reports the installed backend version and missing requirements,
  including FFmpeg or a required JavaScript component;
- the backend ignores ambient user configuration and receives product-owned
  options explicitly;
- product code uses the documented Python embedding API and does not parse
  human-oriented stdout;
- third-party licenses are reviewed for the distributed package form.

FFmpeg/ffprobe may remain an owned shell-free subprocess for probe, finite A/V
merge, demux, or a compatibility relay.

## 5. Source Policy and Existing Contracts

### 5.1 Application-owned source policy

V1 adds one small policy type:

```python
@dataclass(frozen=True)
class MediaSelectionPolicy:
    mode: Literal["auto", "finite", "live"] = "auto"
    require_video: bool = True
    require_audio: bool = False
    max_height: int | None = None
    allow_download: bool = True
    max_download_bytes: int | None = None
    max_duration_seconds: int | None = None
```

The optional application owns this policy. Its selected audio mode determines
`require_audio`; a video-only finite operation need not request synchronized
audio.

`SourceAdapterRegistry.open_media_session(...)` and its context construction
gain one optional source-policy argument. It is carried on `SourceContext` to
the selected adapter. Existing callers pass no policy and preserve existing
behavior. `matches()` remains URL-string-only and offline.

The policy is application/runtime configuration, never workflow JSON. New
quality, language, authentication, or latency controls require demonstrated
product need and a specification amendment; V1 does not expose arbitrary
`yt-dlp` arguments.

### 5.2 Backend-native selection

The kit does not reproduce `yt-dlp`'s format-selection engine. The backend
translates `MediaSelectionPolicy` into a documented native format selector,
lets `yt-dlp` select and merge as required, and records one sanitized outcome:

```python
@dataclass(frozen=True)
class MediaCandidate:
    candidate_id: str
    protocol: str
    container: str | None
    width: int | None
    height: int | None
    has_video: bool
    has_audio: bool
```

`candidate_id` is run-local and opaque. The record contains no URL, header,
cookie, token, signature, credential location, or backend-native result.

The backend's raw extraction dictionary is normalized immediately and never
becomes a public product contract.

### 5.3 Private resolved state

Resolution produces one internal object holding:

- `finite` or `live` mode;
- the sanitized selected candidate;
- for finite media, the owned local artifact path;
- for live media, the selected direct media URI and required request headers;
- enough sanitized metadata to report source identity and selection;
- an idempotent synchronous `close()` operation.

The object has no general serializer. Public projections are explicit and
redacted. There is no public resolver-backend protocol, authorization-reference
type, or asynchronous acquisition-handle API in V1.

V1 supports public content only. Authenticated/private platform connectors are
deferred until a concrete authorization flow can be specified without placing
credentials in source strings or workflow JSON.

## 6. Resolution and Acquisition

### 6.1 Auto detection

For `mode="auto"`, one bounded `yt-dlp` metadata extraction with
`download=False` determines whether the source is live. The same normalized
metadata is reused when the finite path wins; resolution is not repeated just
to choose a format.

If live/finite status is absent or contradictory, the adapter fails with
`source_resolution_failed` and asks the caller to select an explicit mode. It
does not race multiple acquisitions.

### 6.2 Finite media

Finite media follows:

```text
page URL
  -> metadata extraction
  -> backend-native format selection
  -> enforce declared duration/download bounds
  -> download and merge inside the session directory
  -> local file
```

The local file is the normalized result:

- a video-only caller passes it directly to the existing `run` or `stream`
  host;
- the optional live-media application opens the existing synchronized file
  session only when it needs audio or another timed track.

Temporary materialization is deleted on cleanup unless the caller explicitly
requests a retained artifact. The file path is application state and never a
workflow field.

A requested hard byte or duration bound fails closed when `yt-dlp` cannot
enforce it reliably. Unknown size/duration is not treated as safely bounded.

### 6.3 Live media

Live V1 accepts one combined/muxed rendition containing every required track.
Separate live audio and video URLs are not independently opened or joined.

The synchronized demux is extended to accept an HTTP(S) media URI plus private
request headers. It produces the existing `MediaSession`, `VideoPort`,
`AudioPort`, `MediaTimeline`, and `MediaStatus` contracts. A local relay remains
the existing compatibility fallback when the pinned media backend cannot open
that form directly.

The live path is:

```text
page URL
  -> metadata extraction
  -> select one combined live rendition
  -> shared synchronized demux
       -> VideoPort -> RoboflowVideoBinding -> stock InferencePipeline
       -> AudioPort -> bounded windows or persistent transcription
```

Rolling recording, topic matching, highlight lookup, and clip publication are
application concerns built beside these ports; they are not added to the
resolver or a workflow block.

### 6.4 Re-resolution and discontinuity

There is no refresh-in-place contract. If an established live acquisition
fails because its media URL or token expired, the adapter may perform one
bounded re-resolution and reopen under the same `MediaSelectionPolicy`.

On successful reopen it:

1. reports the newly selected sanitized candidate;
2. increments `discontinuity_id`;
3. emits `media.discontinuity` before new media;
4. applies Specification 005 Section 10 unchanged, including audio-session
   restart and prohibition on cross-discontinuity joins.

Failed re-resolution emits `media.error` with `source_refresh_failed` and
terminates the owned session. The adapter does not switch resolver backend,
account, or policy after media has started.

## 7. Why V1 Uses One Backend

`yt-dlp` is selected for V1 because one documented embedding API covers the
required finite-page resolution and can expose live manifest URLs plus request
headers for supported platforms. A single backend keeps selection, dependency,
error, and test surfaces proportional.

Streamlink is not part of V1. It may be proposed in an amendment only if manual
verification shows that a required live target cannot be supported reliably
through `yt-dlp`, or if a distinct retained stream-object capability is needed.
Such an amendment must justify:

- the additional optional dependency;
- a byte-stream or session input to synchronized demux;
- backend precedence;
- service-specific options and their security implications;
- the additional compatibility and lifecycle tests.

The product does not prebuild a generic custom-resolver plugin system in
anticipation of that need.

## 8. Security, Authorization, and Limits

### 8.1 Supported access

V1 handles public content the caller is authorized to process. It does not
bypass DRM, paywalls, authentication, platform restrictions, or geographic or
legal controls. Protected or non-decodable media fails explicitly with
`source_access_denied` or `source_drm_unsupported`.

### 8.2 Sensitive resolution state

Signed media URLs, query tokens, request headers, and backend extraction data:

- remain in private resolved state;
- are never printed, persisted in workflow JSON, or placed in events;
- are redacted before backend logs enter product logging;
- are excluded from public plans and exceptions;
- are destroyed with the resolved source/session lifecycle.

Public source identity and hashes use the sanitized caller URL, not a resolved
signed URI.

### 8.3 Honest network boundary

The kit enforces policy on operations it owns:

- validate the caller URL's scheme and host before invoking the backend;
- validate the top-level selected media URI before passing it to PyAV/FFmpeg;
- apply resolver and media-open timeouts;
- enforce finite download byte/duration bounds or fail closed;
- confine materialized files to the session directory;
- retain Specification 005's bounded live queues and spool.

`yt-dlp` owns its internal HTTP requests, redirects, and DNS behavior. The kit
does not claim to revalidate every backend-internal request without an owned
network proxy. Deployment policy may isolate the process or restrict egress;
that is outside the V1 library contract.

## 9. Preflight, Errors, and CLI Contract

Static workflow `validate` remains network-free and does not construct or
import the resolver backend.

Source preflight and doctor report:

- selected adapter id using the existing `media.source.<adapter_id>` naming;
- whether the `platform` extra is installed;
- installed backend version and required external components;
- supported/unsupported URL matching without media acquisition;
- the exact install action when the backend is absent.

Network metadata extraction occurs only during explicit resolution or
execution, never during static workflow validation.

`SourceResolutionError` gains a stable `code` field. `resolve-source` and the
optional live-media CLI project it into the existing JSON envelope's
`error_code` field. Contract tests pin these codes:

| Code | Meaning |
| --- | --- |
| `source_resolver_unavailable` | The `platform` extra or a required component is absent. |
| `source_unsupported` | No direct adapter or non-generic platform extractor claims the URL. |
| `source_access_denied` | Public acquisition was denied by the platform. |
| `source_drm_unsupported` | The media requires unsupported protected playback. |
| `source_resolution_failed` | Metadata or a usable selected rendition could not be resolved. |
| `source_no_compatible_rendition` | No rendition contains the tracks required by policy. |
| `source_download_limit_exceeded` | Finite materialization exceeded a duration, progress, or post-download size bound. |
| `source_refresh_failed` | An established live source could not be re-resolved. |
| `source_open_failed` | The normalized finite or live media could not be opened. |

Messages remain sanitized and actionable. Backend exception types and raw
responses are diagnostic internals, not public contracts.

`resolve-source --materialize` is finite-only and writes into an explicit or
session-owned output directory. Live resolution is consumed in-process by the
optional application and never emitted as a signed URL.

## 10. Testing Strategy

Ordinary tests are hermetic and follow Specification 006.

### 10.1 Unit tests

- a fake backend covers finite, live, unsupported, access-denied, malformed,
  missing-track, and expiring results;
- adapter-order tests prove scheme-specific/direct sources win, claimed
  platform pages reach `PlatformUrlAdapter`, and unclaimed HTTP(S) remains on
  `HttpAdapter`;
- policy translation is tested only for the six V1 fields;
- public projections contain no URL query, header, token, backend result, or
  sensitive exception text;
- finite bounds fail closed when unknown or exceeded;
- close, temporary-file cleanup, demux, and re-resolution execute exactly once;
- the optional dependency's absence produces `source_resolver_unavailable`.

### 10.2 Contract tests

- workflow JSON rejects resolver, acquisition, credential, and source-policy
  fields;
- `validate` performs no resolver import, construction, or network access;
- direct/native behavior is identical with the optional extra installed or
  absent;
- core `stream` remains the thin stock pipeline host;
- CLI envelopes expose stable error codes and sanitized source identity;
- core packages never import the optional application.

### 10.3 Hermetic integration tests

- a fake embedded resolver maps a loopback page to bounded local media;
- the materialized file produces multiple predictions through the installed
  stock `InferencePipeline`;
- a fake live resolution supplies a combined loopback HLS URI plus headers to
  one synchronized `MediaSession` with video and audio;
- one synthetic expiry re-resolves, emits one discontinuity, and resumes
  without joining across it;
- live CLI JSONL reaches its sink and is flushed before the source terminates;
- the integration-tier egress guard rejects every non-loopback connection.

Automated tests never call YouTube, Twitch, or another public platform. Manual
verification uses caller-owned public content and no committed credentials.
Tests never launch model containers.

### 10.4 Agent-experience test

A clean agent following only the shipped workflow-construction skill must:

1. route a direct HLS URL to core `stream`;
2. route a YouTube VOD page to finite materialization and then a stock host;
3. route a Twitch live page to the optional live-media application;
4. consume JSON output rather than scrape prose;
5. recover from `source_resolver_unavailable` using the exact reported install
   action;
6. keep source policy and credentials out of workflow JSON.

The skill's current statement that all platform ingest is external must be
updated when this specification is implemented. Rolling buffers and publishing
remain external/application responsibilities.

## 11. Implementation Sequence

Implementation uses small focused changes and introduces no phase gates:

1. Add the six-field policy, sanitized candidate/outcome, coded source error,
   and a fake-backed `PlatformUrlAdapter`; register it before `HttpAdapter` and
   prove ordering and optional-dependency behavior.
2. Add the optional `platform` dependency and finite `yt-dlp` backend using its
   documented Python API; implement bounded local materialization.
3. Extend synchronized demux to accept an HTTP(S) URI plus private headers and
   add the combined-live path.
4. Add one bounded live re-resolution path using Specification 005's existing
   discontinuity rules.
5. Extend `resolve-source`, doctor, and the optional live-media application
   with stable JSON errors, finite `--materialize` behavior, and incremental
   live JSONL delivery through the existing event callback.
6. Update README and workflow-construction skill routing, then add the clean-
   agent contract test.
7. Manually verify one public YouTube VOD and one Twitch live source. Record
   YouTube live pages that expose only separate audio/video live renditions as
   a V1 limitation and amendment candidate before considering Streamlink,
   owned A/V muxing, or a video-only live path.

Each change preserves direct and native behavior. No real platform call enters
the ordinary test suite.

## 12. Non-Goals

- Reimplementing `yt-dlp` extractors or claiming every media-bearing webpage
  is supported.
- Streamlink or a generic resolver-plugin ecosystem in V1.
- Authenticated/private media, browser cookies, credential stores, or arbitrary
  extractor arguments.
- DRM circumvention, paywall bypass, ad-removal policy, or unauthorized media
  access.
- A resolver daemon, control API, durable acquisition store, or serialized live
  handle.
- A Roboflow source/download block or platform resolver inside workflow JSON.
- Changing stock `InferencePipeline`, `ExecutionEngine`, or their ownership of
  workflow execution.
- A third workflow host, alternate Livepeer runtime, or provider-specific
  source branch.
- Rolling broadcast storage, topic matching, highlight selection, clip
  publication, or Twitch API mutation in the ingest core.
- Multi-source clock recovery or joining independent A/V URLs in V1.
- Editing or importing vendored `references/` as the product path.

## 13. Completion Definition

This specification is complete when:

1. Decision 032 authorizes the single-adapter, `yt-dlp`-only V1 boundary.
2. A supported public finite page resolves to bounded local media and runs
   through an existing stock host.
3. A supported public live page, with Twitch live as the manual V1 target,
   resolves to one combined synchronized media session feeding stock Roboflow
   video and the existing audio path.
4. Direct sources and the base installation remain unchanged and need no
   optional resolver dependency.
5. The adapter is selected by explicit registry order without HTTP page
   sniffing or a second registry.
6. Format selection is delegated to `yt-dlp`; the kit records only a sanitized
   selected outcome.
7. One live re-resolution produces an explicit discontinuity and preserves
   Specification 005's restart semantics.
8. Finite acquisition, live queues, temporary artifacts, and owned processes
   are bounded and cleaned exactly once on success, failure, timeout, and
   cancellation.
9. Public output contains no signed URL, query token, request header, backend
   response, or sensitive exception text.
10. Static validation remains network-free, core `stream` remains stock, and
    native/direct parity tests pass with the optional extra installed or
    absent.
11. A clean agent can route direct HLS, YouTube VOD, and supported
    combined-rendition live inputs, with Twitch live as the manual V1 target,
    using only the skill and structured CLI output; live JSONL is observable
    before the source terminates.
12. Real platform verification remains explicit and manual; automated tests
    remain hermetic.
