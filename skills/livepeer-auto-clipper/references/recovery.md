# Recovery

Use only CLI help, structured JSON errors, session status, events, and artifact
metadata.

- Source rejection: require a finite readable file or HTTP(S) recording URL,
  then rerun `resolve-source`.
- Provider/auth failure: preserve `endpoint`; repair the reported credential or
  route issue and rerun `doctor`.
- Budget expiry: report partial verified artifacts and ask before increasing
  duration, cost, or artifact limits.
- Missing required output: treat the session as failed even if optional visual
  context exists.
- Artifact checksum failure: do not copy, publish, or present the artifact.

Never recover by importing a checkout, starting a model container, silently
changing provider, or manually constructing unmanifested output.
