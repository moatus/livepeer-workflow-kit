# Decision 013 — Require Verifiable Provider Receipts for Paid Gate Evidence

## Context

Phase 1 and Phase 2 paid evidence previously trusted locally composed JSON
containing job/work identifiers, status codes, work-unit headers, hashes, and a
settlement response. Those fields demonstrate that product code traversed its
expected lifecycle, but they are not provider-authentic: a local process can
fabricate the same document.

The reviewed LOC transport currently returns no normative signed lifecycle
receipt, no authenticated signer key binding, and no independently queryable
receipt whose response can be verified offline. Treating local hashes or a
`verified: true` boolean as provider verification would therefore turn
self-attestation into T2 proof.

## Options

1. Continue accepting structurally complete local lifecycle JSON.
2. Invent a kit-specific signature/canonicalization protocol.
3. Require cryptographically or independently verifiable provider-origin
   lifecycle material and fail closed until LOC publishes that contract.

## Choice

Choose option 3.

- Paid producers require the human account hard-spend-cap confirmation before
  any catalog, job, broker, signer, or settlement network request.
- Producers preserve only bounded input provenance, exact catalog binding,
  response hashes, request/job/work identifiers, unit/payment fields, and
  lifecycle ordering. Raw response bodies, credentials, payment envelopes, and
  generic tokens are not copied into gate evidence.
- A Phase 1 paid supplementary proof and the Phase 2 endpoint-provider check
  can pass only after the gate itself verifies provider-origin lifecycle
  material. Local source hashes, wrapper metadata, and self-declared
  verification flags are never sufficient.
- The current LOC result is recorded as
  `loc_provider_receipt_unverifiable`; the adapter may compose useful
  `external_blocked` evidence but cannot make either gate green or repeat the
  paid request.
- Enabling the proof requires LOC to publish canonical lifecycle receipt bytes,
  a signature over those bytes, an authenticated signer key/key-ID binding,
  and replay-resistant job/work/request plus settlement fields, or an
  equivalently independent receipt API with an authenticated response. A
  verifier and canonical invalid-signature/replay fixtures must land before
  such material receives gate credit.

## Consequences and verification

- Existing and future unsigned LOC captures remain red even if every local
  structural field is internally consistent.
- Phase 1 cross-checks the exact Phase 2 provider and catalog files, proof and
  lifecycle hashes, input source, request order, identifiers, settlement, and
  pre-network spend-cap confirmation.
- Phase 2 binds the endpoint proof to the exact catalog evidence ID, file hash,
  response hash, and observation time, with a five-minute selection-freshness
  ceiling and canonical producer identity.
- Paid CLI modes are mutually exclusive. Evidence output is secret-scanned and
  published with symlink/race-safe atomic semantics. Publication is
  no-overwrite by default; an operator must opt into reviewed regeneration
  with `--replace-existing-evidence`, and concurrent no-overwrite attempts
  have exactly one winner.
- Catalog and provider documents, including the unneeded-but-provenance-bound
  raw catalog, are generically credential-scanned before a temporary evidence
  inode is created. Sensitive key recognition canonicalizes snake, kebab,
  camel, and Pascal spellings; every nonempty sensitive value is rejected
  except the exact allowlisted `REDACTED`/`[REDACTED]` sentinels. Substrings
  such as `redacted`, `placeholder`, `omitted`, or `not stored` never confer an
  exemption. Rejected material therefore never reaches evidence storage.
- A credentialed `gateway_sdk` continuation never refreshes or wraps the
  catalog. Before gateway activity it reads and hashes one regular,
  non-symlink catalog inode, verifies the prior endpoint/catalog structure and
  exact ID/file/response/time binding, and enforces a one-hour continuation
  ceiling plus a five-minute future-clock skew allowance.
- The Phase 1 importer applies the same explicit five-minute future-clock skew
  ceiling to endpoint, catalog, producer, and cap-confirmation timestamps.
  That validation clock is not added to or hashed into the evidence chain.
- The importer and Phase 1 gate open each paid source once with no-follow and
  close-on-exec semantics, require a regular file, read one inode once, reject
  metadata changes during the read, and parse and hash the exact same byte
  snapshot. Symlinks and atomic path swaps fail closed; paths are never
  reopened to obtain a separately raced hash.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`: T2 paid-evidence authenticity
  and environment requirements.
- `../proposal/livepeer-agent-media-product-spec.md`: provider/payment
  provenance and fail-closed receipt verification.
