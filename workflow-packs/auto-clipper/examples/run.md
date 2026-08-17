# Run Auto-Clipper

Use a finite local recording or HTTP(S) recording URL and select the endpoint
provider explicitly:

```bash
livepeer-roboflow resolve-source "$RECORDING_URL" --json
livepeer-roboflow doctor auto-clipper \
  --source "$RECORDING_URL" \
  --provider endpoint \
  --json
livepeer-roboflow run-session auto-clipper \
  --source "$RECORDING_URL" \
  --provider endpoint \
  --duration 600 \
  --max-cost-usd 3 \
  --json
```

Use the returned session ID to inspect progress and retrieve outputs:

```bash
livepeer-roboflow status "$SESSION_ID" --json
livepeer-roboflow events "$SESSION_ID" --tail 20 --json
livepeer-roboflow artifacts list "$SESSION_ID" --json
livepeer-roboflow artifacts get "$SESSION_ID" "$ARTIFACT_ID" \
  --output ./verified-output \
  --json
```

The artifact command verifies the manifest checksum. Review the captioned clips
and publish manifest, then obtain explicit approval before posting anything to
an external service.
