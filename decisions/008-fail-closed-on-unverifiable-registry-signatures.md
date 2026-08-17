# Decision 008 — Fail Closed on Unverifiable Registry Signatures

## Context

The Foundation discovery service can ingest Livepeer Modules v3 manifests and
coordinator envelopes. Their current envelopes name signature algorithms, but
the reviewed contracts do not define all information needed for interoperable
verification:

- the exact canonical signed bytes and personal-sign domain/recovery rules for
  the Ethereum envelope;
- the exact coordinator signed bytes and authenticated ed25519 public-key or
  key-ID distribution bound to orchestrator identity.

Accepting structurally valid signatures as verified would let untrusted
network claims become agent recommendations. Inventing local canonicalization
or key-distribution rules would create a Foundation-only protocol incompatible
with publishers.

## Options

1. Treat a well-formed signature envelope as verified.
2. Define local canonicalization and trust rules in `discovery-service`.
3. Validate envelope structure, reject unverifiable signed manifests in
   production, and preserve the last-known-good dataset until normative trust
   material exists.

## Choice

Choose option 3.

- Production parsing fails closed for unsupported, malformed, or
  unauthenticated signature envelopes.
- Refresh never replaces a populated dataset when an enabled source fails or
  the candidate replacement is empty.
- Curated catalog compatibility remains available, but the affected dynamic
  access path reports `unknown`, `not_observed`, or `stale`; it never borrows
  endpoint evidence.
- Verification can be enabled only through an injected verifier covered by
  canonical-byte, signer-binding, invalid-signature, and replay fixtures
  derived from the normative publisher contract.

## Consequences and verification

- The service is safe to deploy before registry trust material is finalized,
  but a signed registry source cannot contribute verified rows yet.
- Phase 5 live evidence must report the actual access-path state and may not
  claim gateway observations that were rejected.
- This decision does not create a new discovery protocol or change operator
  manifests.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`, Phase 5 Foundation discovery
  integrity boundary.
- `../proposal/livepeer-agent-media-product-spec.md`, capability-registry
  provenance and verification behavior.
