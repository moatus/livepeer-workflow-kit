# Decision 003 — Defer Live Gateway SDK Parity Until Signer Provisioning

## Context

Phase 2 requires the same capability call to work through both `endpoint` and
`gateway_sdk`, including a T2 live-network check. The endpoint path has funded LOC
credentials, but the clearinghouse-issued remote-signer credentials required by
`livepeer-python-gateway` are not provisioned. Signer credential provisioning is an
explicit human touchpoint in the roadmap. A fake live call, an endpoint fallback, or a
repository-only signer would not test the Livepeer-native payment/session path.

The installed gateway libraries also precede the consolidated
`reserve_session`/`call_runner` payment-streaming surface. The communications contract is
stable (`signer_url`, `signer_headers`, reserved runner session, native request, cleanup);
the SDK method locations are expected to change.

## Options

1. Block all Phase 2 implementation until signer credentials and the consolidated SDK
   methods are available.
2. Silently route `gateway_sdk` calls through LOC endpoints and label that as parity.
3. Implement the provider against an injected reservation/session transport, exhaustively
   test signer forwarding, native calls, normalization, failure behavior, and cleanup
   offline, and retain the real `gateway_sdk` T2 call as an explicit credential-gated
   sub-gate.

## Choice

Option 3. `gateway_sdk` is a distinct provider and never falls back to `endpoint`. Its
configuration contract is:

- `LIVEPEER_GATEWAY_SIGNER_URL` (with `LIVEPEER_SIGNER` accepted only as the upstream SDK
  compatibility name)
- `LIVEPEER_GATEWAY_SIGNER_HEADERS_JSON`
- optional `LIVEPEER_GATEWAY_DISCOVERY_URL`
- optional comma-separated `LIVEPEER_GATEWAY_ORCHESTRATORS`

Offline tests must inject the same `reserve_session`/`call_runner` or native-session
transport boundary the real SDK will use and prove that signer headers reach discovery,
reservation, and payment calls without appearing in normalized results.

This is a scheduling deviation, not a weakened exit criterion. Phase 2 does not pass
until a clearinghouse provisions the signer URL and signer headers and the live parity
sub-gate runs one bounded capability through `gateway_sdk`.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`, Phase 2 provider implementation, exit
  criteria, and environment credential names.
- `../proposal/livepeer-agent-media-product-spec.md`, gateway SDK auth/configuration and
  credential-gated live validation.

