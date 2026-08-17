---
name: livepeer-auto-clipper
description: Turn a finite local recording or recording URL into ranked, captioned vertical clips through the installed Livepeer Agent Media plugin. Use when a user asks for shorts, highlights, social clips, portrait clips, captions, or a publish-ready handoff from a long recording.
---

# Livepeer Auto-Clipper

Use the installed `livepeer-roboflow` CLI. If it is unavailable, use the
plugin's `scripts/livepeer-cli` launcher. Do not inspect a source checkout or
invoke implementation scripts.

## Guardrails

- Accept a finite file or HTTP(S) recording. Reject a live/unbounded source
  with an actionable explanation.
- Choose the provider explicitly and never silently switch providers after a
  failure. See "Providers" below.
- Keep the run bounded by duration, cost, and artifact expectations.
- Never start model containers or put source, audio, cutting, or captioning
  blocks in portable workflow JSON.
- Treat browser capture and subjective clip quality as T4 human paths.
- Never publish externally without explicit human approval.

## Providers

- `--provider endpoint` is the production, paid path (Tier 2). It uses the
  Livepeer data plane for vision, transcription, and Qwen ranking. Prefer it
  whenever a paid data plane is available and authorized.
- `--provider runner` is the explicit, non-paid **T1 development** path
  (Decision 010/011). Use it only when the paid data plane is unavailable or
  unauthorized. It produces real, local, captioned vertical clips: transcription
  and moment ranking come from deterministic, clearly-synthetic recorded
  providers (their word timestamps are model-shaped synthetic, not
  model-returned; captions are placeholder text). Vision is not recorded — it
  runs for real against an already-running self-hosted binding over exactly one
  locally extracted, bounded frame, and the run stops if that one-frame proof
  does not hold. It is non-paid and **never** T2-eligible and never proves model
  quality, catalog compatibility, routing, payment, or settlement. Report it as
  T1/non-paid and never relabel it as production or T2.
- Never fall back between providers automatically. Pick one explicitly per run.

## Run

Before paid execution, establish the recording, desired clip count or duration,
and acceptable cost. Use pack defaults when the user has no preference.

```bash
livepeer-roboflow capabilities --configured-only --json
livepeer-roboflow search --task transcribe --provider endpoint \
  --configured-only --json
livepeer-roboflow search --task chat --provider endpoint \
  --configured-only --json
livepeer-roboflow resolve-source RECORDING_URL --json
livepeer-roboflow doctor auto-clipper \
  --source RECORDING_URL --provider endpoint --json
livepeer-roboflow run-session auto-clipper \
  --source RECORDING_URL --provider endpoint --json
```

When no paid data plane is available or authorized, substitute
`--provider runner` in the `doctor` and `run-session` commands to run the same
recipe locally as a non-paid T1 development run (see "Providers"). A runner
`doctor` requires the real self-hosted `vision.screen_understanding` binding to
be reachable (a dead vision binding fails doctor) and treats the recorded
transcription and ranking capabilities as advisory.

Use the returned session ID:

```bash
livepeer-roboflow status SESSION_ID --json
livepeer-roboflow events SESSION_ID --tail 20 --json
livepeer-roboflow artifacts list SESSION_ID --json
livepeer-roboflow artifacts get SESSION_ID ARTIFACT_ID \
  --output OUTPUT_PATH --json
```

Do not claim success until the session is completed and every delivered clip
has been retrieved through the manifest with a verified checksum.

## Handoff

Return the source adapter, provider, session ID and state, selected moment
timings, clip paths, caption paths, verified checksums, and usage/budget
summary. Distinguish publish-ready artifacts from published media.

Read:

- `references/outputs.md` to validate the required outputs.
- `references/recovery.md` when a command or session fails.
- `references/publishing.md` before preparing an external publishing action.
