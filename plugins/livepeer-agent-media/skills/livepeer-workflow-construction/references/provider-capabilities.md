# Livepeer Provider Calls

Read this only when a workflow contains Livepeer blocks or the user asks for a
direct Livepeer capability call.

## Choosing a Provider

Inspect `blocks --json` or `describe-block BLOCK_TYPE --json` for the selected
block's Livepeer metadata:

```bash
livepeer-roboflow blocks --json
livepeer-roboflow describe-block roboflow_livepeer_blocks/livepeer_text_completion@v1 --json
```

Use only providers listed for that block and respect `executability` reasons.
Do not retry through a different provider unless the user explicitly changes
the provider choice.

Catalog executability means the request/response contract is verified, not
that live capacity exists right now. Before the first paid run of a selected
Gateway app, preflight with `doctor --provider gateway_sdk --network-discovery
--gateway-application <app>`; `gateway_no_runner_available` means reroute or
wait, not local misconfiguration.

## Access

`endpoint` needs configured endpoint API access, for example
`LIVEPEER_OPEN_CLEARINGHOUSE_API_KEY` and optionally
`LIVEPEER_OPEN_CLEARINGHOUSE_URL`.

`gateway_sdk` uses configured Gateway SDK access, for example
`LIVEPEER_GATEWAY_TOKEN`, and optionally accepts `--max-price-wei` to hard-cap
spend:

```bash
livepeer-roboflow run --workflow workflow.json --provider gateway_sdk --timeout-seconds 5 --json
livepeer-roboflow run --workflow workflow.json --provider gateway_sdk --max-price-wei POSITIVE_INTEGER --timeout-seconds 5 --json
```

If discovery finds a compatible application whose price metadata is missing, a
numeric ceiling fails closed by default. The person launching the run may
explicitly accept that risk:

```bash
livepeer-roboflow run --workflow workflow.json --provider gateway_sdk --max-price-wei POSITIVE_INTEGER --allow-unpriced-gateway-spend --timeout-seconds 5 --json
```

This keeps the ceiling for authorizations with known wei amounts, but an
unknown-price authorization is outside that ceiling. The Gateway account
allowance and timeout are its safeguards. Use the flag only with the user's
explicit authorization, and never add it to workflow JSON or block inputs. It
does not solve missing routing or missing request/response schemas.

Never place credentials in workflow JSON, command arguments, generated files,
or handoffs. Use `--timeout-seconds` with `run` and
`--operation-timeout-seconds` with `stream` to bound Livepeer provider work.
Realtime transcription streams at ~1x media duration; background long runs and
keep building.

## Operator Route Overlay

`LIVEPEER_GATEWAY_ORCHESTRATORS` is an operator route overlay. It may be set
beside `LIVEPEER_GATEWAY_TOKEN`; when non-empty, its comma-separated routes
replace the orchestrator routes parsed from the composite token. It is
runtime/operator configuration: never place the overlay, the token, or any
provider setting in workflow JSON. This section is the normative owner of the
overlay contract.

## Capability Discovery

Use capability discovery only when the user needs a specific offering beyond
the installed block schema:

```bash
livepeer-roboflow capabilities --offline --json
livepeer-roboflow search --task transcribe --configured-only --json
```

These commands inspect capability availability. Workflow authoring still uses
`blocks` and `describe-block`.
