# Canonical Remote Runner Outages

The transcription and vision services are remote, orchestrator-hosted Livepeer
runners consumed by URL. Normal development and gates consume their URLs
through capability discovery; they never start model containers locally.
Vision is model-agnostic — no single model is canonical for `openai:vision`,
and vision proofs are image-first (one small image or one extracted frame,
never heavy video inference), per Decision 009.

## Operational owner

The escalation contact is the operator of the orchestrator GPU host, reached
through the project human-escalation channel. Only that operator may redeploy a
canonical GPU runner. Engineering agents own diagnosis, evidence collection,
route/configuration fixes, and test retries before escalation.

The canonical implementation repositories are:

- `audio-diarized-transcription-runner/` for
  `openai:audio-transcriptions`
- `florence-2-runner/` for `openai:vision` — one reference vision runner;
  vision is model-agnostic and the remote Livepeer endpoint may serve any
  advertised vision model (Decision 009)

## Diagnosis

1. Record the UTC failure time, capability, offering, provider, request or
   correlation ID, and the last known passing evidence ID. Never record
   credentials or payment headers.
2. Resolve the current route through `livepeer-roboflow capabilities --json`
   and run the relevant pack `doctor` command. Do not assume a URL copied from
   an older run is current.
3. Probe only the discovered health/readiness URL. Distinguish:
   - discovery or authentication failure;
   - broker/route failure while the runner remains healthy;
   - transport-only failure, such as restricted WebRTC/UDP;
   - runner health/readiness failure.
4. Reproduce once with the smallest bounded file-based request. Do not loop
   paid calls and do not launch a replacement model container.
5. Check `runners.toml`, environment overrides, and the LOC route envelope for
   a stale or mismatched URL before declaring the remote runner dead.

## Escalation packet

Escalate to the orchestrator GPU-host operator only when the canonical
health/readiness probe remains unavailable or unhealthy and route/configuration
causes have been excluded. Include:

- runner repository and capability/offering;
- UTC first/last failure times;
- redacted route host and health status/body;
- bounded reproduction command and result;
- last passing gate evidence ID;
- confirmation that no local model container was started.

After the operator confirms redeployment, rerun health/readiness, one minimal
bounded capability proof, and the affected cumulative gate. A new evidence
record must replace the stale live proof; do not edit an old result to say that
the runner recovered.
