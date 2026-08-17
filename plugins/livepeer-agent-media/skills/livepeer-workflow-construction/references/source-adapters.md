# Source Adapter Selection

The runtime adapter registry—not workflow JSON—owns media sources.

## Discover Before Choosing

Run:

```bash
livepeer-roboflow capabilities --json
livepeer-roboflow doctor --json
livepeer-roboflow resolve-source SOURCE --json
```

Use the returned adapter IDs, tiers, requirements, and actions. Installed YAML
adapter templates may extend the built-ins, so do not present a hardcoded
two-choice wizard.

## Common Built-ins

- Tier 1 direct: readable file, numeric/video device, HTTP(S), HLS, RTSP, and
  RTMP pull.
- Tier 2 managed: screen, microphone, restricted command sidecar, and one-input
  ffmpeg AV fanout.
- Tier 3 listener: managed MediaMTX-backed `obs:`, `browser:`, or
  `mediamtx:` source plans.

The registry may normalize the user source to a different video URI and may
create an audio tap. Use the returned plan rather than deriving either value.
The runtime owns process/listener cleanup.

## Agent-Drivable Paths

Prefer:

1. File paths for recordings and repeatable tests.
2. HTTP(S)/HLS/RTSP/RTMP pull for reachable network media.
3. ffmpeg-published RTMP for automated live listener tests.
4. Screen/microphone/device only when the host exposes the resource and doctor
   passes.

For an RTMP listener, start/lease it through `resolve-source`; then publish the
fixture or source to the returned publish URI. Do not run a model container or
invent a listener URL.

## Browser Is T4

Browser capture requires human browser permissions/UI and viable WebRTC
networking. Label it T4 and ask for the human action exposed by the adapter's
structured `actions`. Do not use browser capture in unattended validation and
do not hardcode browser-specific signaling endpoints.

## Failure Boundaries

- no matching adapter: source syntax unsupported; show registry choices
- preflight failure: follow the adapter's requirements/actions
- listener startup failure: report binary/port failure; do not return predicted
  endpoints as success
- publisher absent: keep the session pending only within its bounded timeout
- cleanup failure: preserve the session/event evidence

Never move source capture into a Roboflow block to bypass an adapter error.
