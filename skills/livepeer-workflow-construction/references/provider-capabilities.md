# Providers and Capabilities

Select compute through the merged capability registry.

## Search

Start broad:

```bash
livepeer-roboflow search --task transcribe --configured-only --json
livepeer-roboflow search --feature screen --configured-only --json
```

Then constrain `--transport`, `--provider`, `--capability`, or `--offering`
only when the task requires it. Record the selected entry and provider in the
handoff.

For one exact Foundation offering/provider selection, request its non-secret
execution configuration:

```bash
livepeer-roboflow search \
  --offering whisper-large-v3 \
  --provider endpoint \
  --resolve-access \
  --json
```

`--resolve-access` requires exactly one Foundation API profile. It validates
`POST /v1/resolve`, preserves provider-owned routing, and reports the kit's
canonical environment-variable names without returning credential values.

The registry merges configured local manifests with endpoint discovery and
preserves provider availability. It is not a fixed model list.

Set `LIVEPEER_FOUNDATION_DISCOVERY_URL` or pass `--foundation-url` to make the
public Foundation task/feature/API-profile catalog the discovery source. The
client uses only non-executing catalog search/resolution operations, validates
their versioned responses strictly, and uses a bounded timeout
(`LIVEPEER_FOUNDATION_DISCOVERY_TIMEOUT_SECONDS`, default 5 seconds). Each entry
includes its API profile, guide hash, catalog provenance, availability source,
and observation time.

When the Foundation URL is absent or temporarily unavailable, discovery
records that fallback in the JSON result and uses the legacy endpoint catalog
when configured, then local `runners.toml`. This is only catalog fallback:
execution never switches between `endpoint` and `gateway_sdk`.

## Provider Boundary

- `endpoint`: a hosted URL-addressed route whose provider manages network
  routing and payment. The currently configured LOC service is one endpoint
  implementation; its authentication uses
  `LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY`, and its optional URL override is
  `LIVEPEER_OPEN_CLEARINGHOUSE_URL`.
- `gateway_sdk`: official `livepeer-gateway` 1.x path. Prefer the composite
  `LIVEPEER_GATEWAY_TOKEN`, which the product expands in memory only through
  the SDK public `parse_token` API. Decomposed signer URL/headers remain
  compatible; discovery uses its separate
  `LIVEPEER_GATEWAY_DISCOVERY_HEADERS_JSON` trust domain. Never configure both
  token and decomposed origins. An official parsed token may return
  `signer_headers=None`; the product safely represents that as an empty header
  mapping. This provider requires Python 3.12+.
- `runner`: explicit T0/T1 development access to an already-running
  self-hosted service bound in `runners.toml`. It performs no Livepeer
  discovery, reservation, payment, or settlement and is T2-ineligible.

Always pass `--provider`. Never retry through another provider implicitly.
Provider selection affects authorization, reservation/payment lifecycle, and
transport, but normalized task results keep the same product envelope.

For a bounded local image check:

```bash
livepeer-roboflow analyze ./frame.png \
  --provider runner --max-total-units 1 --offline --json
```

The image must be at most 512 pixels per side and 1 MiB. The command does not
start the runner. Its result must report `payment_handling=none`,
`testing_tier=T1`, and `t2_eligible=false`.

For `meeting-memory` sessions on `runner`, the CLI enforces a single-frame
vision sampling ceiling for the requested session duration. The JSON budget
reports both requested and effective `max_fps` when this cap applies. Do not
raise the effective rate or retry additional image operations within that
block lifecycle. Pass `--max-cost-usd 0` to state the runner's hard non-paid
boundary explicitly; zero is rejected for production providers.

Decision 012 also selects `bounded_http_at_eof` audio for finite
meeting-memory sources under explicit `runner`. The runtime consumes the one
existing PCM tap through EOF and calls the canonical bounded audio endpoint
once. The result is genuine (`recorded=false`) but self-hosted, non-paid,
zero-cost, T1, and T2-ineligible. It rejects placeholder/fake identity and
never falls back. Live sources still require real streaming.

## Credentials

Use credentials already provisioned in the environment. Never put them in
workflow JSON, command arguments, generated scripts, artifacts, event logs, or
handoffs. Do not echo environment values.

If provider auth is missing:

1. Stop before a paid call.
2. Return the structured doctor/search error.

Use `doctor --provider gateway_sdk --json` for local parsing and availability.
Its states are `not_configured`, `configured_unverified`, `discovery_ready`,
`execution_ready`, and `externally_blocked`. Network discovery occurs only
with `--network-discovery`; doctor never performs application work or payment.
Unsupported Python or an unavailable SDK is `externally_blocked` even with no
configured credential, while `not_configured` means the SDK is available and
only configuration is absent.

The official SDK has one narrow signer-origin discovery behavior: when no
explicit discovery URL is configured, it derives `/discover-orchestrators`
from the signer URL's origin and sends signer headers only to that route.
Signer headers are never sent to an independently configured discovery origin
or to an application; an explicit discovery URL uses only its separately
configured discovery headers.
3. Ask for the exact provider credential named by its action.

Treat signer provisioning, wallet changes, and spend anomalies as external
human touchpoints.

## Spend

Set finite duration/work-unit limits for sessions. Check usage, payment, and
budget events after the run. If observed use exceeds the requested cap or
balance behavior is surprising, stop further paid calls and escalate with
redacted evidence.
