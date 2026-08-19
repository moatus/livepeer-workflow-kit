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

Never place credentials in workflow JSON, command arguments, generated files,
or handoffs. Use `--timeout-seconds` to bound Livepeer provider work.

## Capability Discovery

Use capability discovery only when the user needs a specific offering beyond
the installed block schema:

```bash
livepeer-roboflow capabilities --offline --json
livepeer-roboflow search --task transcribe --configured-only --json
```

These commands inspect capability availability. Workflow authoring still uses
`blocks` and `describe-block`.
