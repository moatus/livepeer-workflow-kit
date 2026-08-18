# Historical Gateway SDK bounded text completion canary (M3)

> Historical evidence only. This is not a current execution guide. Decision
> 020 removed route-observation and zero-retry prerequisites; use
> `finite-text-completion-workflow.md` for the current command.

M3 exposes one provider-neutral direct task: `text.completion`. It is a
transport/application-profile canary, not media proof and not a Roboflow block.
The eventual discriminator `roboflow_livepeer_blocks/livepeer_text_completion@v1` is reserved in
capability metadata only; M4 owns its implementation, registration, builder,
golden workflow, and authored execution path.

## Reviewed application contract

Compatibility is explicit metadata. The packaged profile statically reviews
the application identity `vllm/qwen3-coder-30b` against the durable in-kit M0
canary/inspection evidence and reviewed request schema in
`gates/gateway-sdk-primary/evidence/m3-reviewed-application-contract.json`.
That review is `compatible_unverified`, not a current route observation. The
selected SDK candidate's public
`LiveRunnerInstance.app` must match that identity exactly. No model-name,
offering-name, or `vllm` substring enables execution.

Credentials plus the static review still produce `executable=false` with
`live_discovery_required`. Only a credentialed, fresh read-only route observation containing
the exact application, execution mode, availability, price/unit, source, and
capture time can produce `compatible_observed` and `executable=true`. Offline
metadata names the expected price unit and profile bounds but has no current
`price_value`, `captured_at`, or availability claim.

Freshness is derived locally from timezone-aware `captured_at`, not trusted
from supplier `fresh=true` alone. The inclusive maximum age is 300 seconds and
the inclusive future-clock-skew allowance is 30 seconds. Invalid, naive,
incomplete, mismatched, unavailable, stale, materially future, untrusted-source,
and supplier-not-fresh observations remain non-executable with a stable
`observation_freshness_reason`. Tests inject the UTC clock; production uses the
current UTC time.

The SDK sends one `POST` to the discovered candidate URL with:

```json
{
  "model": "vllm/qwen3-coder-30b",
  "messages": [{"role": "user", "content": "..."}],
  "max_tokens": 1,
  "temperature": 0,
  "stream": false
}
```

The request has no generic capability envelope, credentials, runner URL,
payment state, retry controls, or fallback selector. The former kit-owned
zero-retry rule is superseded: Decision 020 preserves official SDK defaults,
reports unexposed retry counts as unknown, and records signer authorization
attempts from the cumulative ledger.

## Bounds and normalization

- prompt: one non-whitespace UTF-8 string without unsafe control characters,
  at most 256 bytes;
- `max_tokens`: integer 1..16, default 1;
- temperature: finite number 0..2, default 0;
- `stream`: exactly false;
- operation count: a real integer (not bool/float/Decimal/string), exactly one;
- timeout: positive and at most 30 seconds;
- response: canonical JSON at most 64 KiB and completion text at most 4 KiB.

One OpenAI chat-completion choice is normalized to text, optional finish
reason/model, optional bounded token/duration usage, `operation_count=1`, raw
safe JSON, content type, and canonical SHA-256. The canonical persisted
`data.raw` document is defined first; deterministic UTF-8 JSON bytes
(`sort_keys=true`, compact separators, `ensure_ascii=false`, NaN forbidden) are
then hashed for both `data.raw_sha256` and
`provider_metadata.response_sha256`. An independent verifier hashing persisted
`data.raw` reproduces both values. Transport-only content-type data and
quarantined runner application claims are neither persisted nor included in a
hash of a different document. M2's provider-owned application,
price/budget, payment classification, identity hashes, retry/fallback, cleanup,
and session fields remain authoritative. A runner-supplied application value is
non-authoritative and quarantined rather than treated as a successful trust
check. Streaming chunks, multiple choices, token-bound overruns, inconsistent
usage, structurally malformed/non-chat JSON, and nested payment/session/
provider/receipt/settlement-shaped claims fail closed without persisting the
hostile response.

The `livepeer.cli.v1` recursive redactor tokenizes snake, kebab, dotted/spaced,
Pascal/camel, and acronym-transition key names before applying explicit
credential semantics. It preserves only shape-valid numeric/schema fields such
as `max_tokens`, the explicitly known prompt/completion/total token counters,
`*_token_count`, token-usage/request-bound mappings, and canonical hashes. A
non-numeric value cannot hide beneath a numeric-safe name. All other
token/tokens suffixes and X-Token forms are credential-shaped, including JWT,
ID, CSRF, client, user, service, delegation, identity, and secret tokens. The
same default-redaction rule covers fused lowercase forms such as `idtoken`,
`nodetoken`, `webhooksecret`, bare JWT/JWTs, signing/secret/encryption/private/API
keys, and passphrases, plus the existing credential headers, secrets,
authorization/cookies, and case/separator variants. M3 applies this
classification before raw hashing, so later CLI redaction cannot invalidate
hash recomputation.

The wheel and plugin include the sanitized M0 canary, sanitized M0 read-only
inspection, and reviewed M3 application contract under
`share/livepeer-agent-media/gateway-sdk-primary/evidence/`, allowing a
repo-isolated evaluator to follow the provenance chain without credentials,
raw discovery documents, or runner URLs.

## Local validation and external boundary

```bash
python3 gates/gateway-sdk-primary/run_m3.py --json
```

T0 uses an injected deterministic application stub. T1 uses the real installed
`livepeer-gateway==1.0.0` against ephemeral `127.0.0.1` discovery, signer, and
application routes under a non-loopback egress guard. The signer data is inert;
the runner price is zero. The gate does not source `.env`, contact Livepeer or
PymtHouse, make a paid/model request, mutate a wallet/account, browse, or access
a package index.
