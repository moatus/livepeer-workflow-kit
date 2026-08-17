# Gateway SDK Route Discovery Diagnostics

This is the offline-readiness contract for the M5 read-only route producer.
It does not authorize discovery, workflow execution, application calls, or
payment. M5 remains at zero paid application jobs and M6 has not started.

## Shipped surface

An operator may later use the shipped global doctor only after separate live
authorization:

```bash
livepeer-roboflow doctor \
  --provider gateway_sdk \
  --network-discovery \
  --gateway-application <reviewed-application> \
  --gateway-route-observation-output ./route.json \
  --gateway-route-discovery-failure-output ./route.failure.json \
  --json
```

The failure-output flag is optional. Without it, the deterministic sibling is
`<observation>.failure.json`.

Success atomically writes and reparses only the strict route observation, then
removes a stale failure artifact. Failure removes any observation and temporary
files, atomically writes and reparses only
`livepeer.gateway_sdk_primary.route_discovery_failure.v2`, and returns the same
validated document under the `livepeer.cli.v1` result. Read-only or invalid
destinations produce stable `route_observation_write_failed` or
`route_observation_invalid` codes without paths or inner exception text.

## Failure privacy contract

The failure schema contains only four explicit candidate counters, normalized
rejection counts, application hashes, validated modes and price dimensions,
fully projected candidate identity hashes and safe identity field sets,
unique-cheapest status, logical
discovery accounting, and literal zero-operation attestations. It contains no
URLs, raw SDK objects/documents, headers, credentials, raw unreviewed
applications, malformed prices, receipts, sessions, or payment identities.

Foreign applications are filtered before strict candidate validation. For the
reviewed M5 route, same-application non-`single_shot` candidates are counted as
`execution_mode_not_target` and excluded before price comparison. Every
genuinely eligible candidate remains strict: malformed required contract or
price fields abort the route,
mixed currency/unit dimensions fail closed, and equal lowest prices remain an
ambiguous tie. Optional public URL/runner/orchestrator identity fields are used
when present but are not invented or required. The domain-separated candidate
hash always includes the reviewed application, normalized mode, and exact
typed price contract; its persisted field set enables exact recomputation
without exposing raw URL or identity values. Derived identities must distinguish
all eligible candidates, and identity hashes never break a price tie.

## Historical boundary

The 2026-08-16 discovery-only command was not retried. Its recovered stdout
SHA-256 is
`7ff23a0f99a52804f779679ca3796066ba56a300d2c70ba38af67b0d35313f4a`.
The historical command did not retain its underlying diagnostic, so it remains
blocked evidence rather than a route observation. This patch is offline
diagnostic readiness only; it does not supply a route price or justify asking
the user for a native ceiling.
