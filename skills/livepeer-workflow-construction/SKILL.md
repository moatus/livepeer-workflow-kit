---
name: livepeer-workflow-construction
description: Discover installed Roboflow blocks, author or build portable workflow JSON, validate it statically, run it through the livepeer-roboflow JSON CLI, and read normal workflow outputs.
---

# Livepeer Workflow Construction

Operate the installed product surface:

```text
workflow + inputs [+ Livepeer runtime options] = Roboflow outputs
```

Use `livepeer-roboflow` from `PATH`. If it is absent and this skill came from
the plugin, use the plugin's `scripts/livepeer-cli` launcher; read
`references/installation.md` only when CLI discovery fails. Never require or
inspect a source checkout to finish a user task.

## Guardrails

- Use `--json` and consume the `livepeer.cli.v1` envelope.
- Discover available blocks with the CLI; do not keep a copied block list.
- Keep workflow JSON portable: provider choice, credentials, and runtime
  limits are command options or environment configuration, not graph fields.
- Native-only workflows need no Livepeer provider option or Livepeer setup.
- Never print, persist, or return credentials.
- Never edit or import a Roboflow fork/reference checkout as the product path.
- Never start model containers.

## Normal Loop

1. Discover installed blocks:

   ```bash
   livepeer-roboflow blocks --json
   ```

2. Build from a shipped resource or author portable Roboflow JSON:

   ```bash
   livepeer-roboflow build text-completion-single-block --output workflow.json --json
   ```

   When writing or editing JSON yourself, fetch exact schemas for chosen block
   discriminators:

   ```bash
   livepeer-roboflow describe-block BLOCK_TYPE --json
   ```

3. Validate the materialized workflow:

   ```bash
   livepeer-roboflow validate workflow.json --json
   ```

4. Run the workflow:

   ```bash
   livepeer-roboflow run --workflow workflow.json --json
   livepeer-roboflow run --workflow workflow.json --input prompt='"Reply with OK."' --provider endpoint --json
   ```

5. Read `result.outputs` from the `run` envelope. On failure, keep the
   redacted envelope and use scalar `error`, top-level `error_code` when
   present, and any command-specific `result` or `suggested_fix` fields.

For Livepeer blocks, run with `--provider endpoint` when endpoint API access
is configured; run with `--provider gateway_sdk` when Gateway SDK access is
configured; add optional `--max-price-wei POSITIVE_INTEGER` when the user
wants to hard-cap Gateway SDK spend. Use `--timeout-seconds DECIMAL` to bound Livepeer provider work.

## Authoring Notes

- Use canonical discriminators from `blocks --json`; compatibility aliases are
  for reading older workflows only.
- The catalog marks Livepeer-origin blocks and reports their capability,
  driver, providers, and executability reasons.
- Standard Roboflow blocks should be treated exactly as their installed
  `describe-block` schemas declare them.
- Media values enter through ordinary workflow inputs or paths accepted by the
  selected block; do not add source or capture nodes.
- Validate after every edit and before every run.

Read:

- `references/cli-contract.md` for exact JSON envelope fields and command
  options.
- `references/authoring-cookbook.md` when creating or changing workflow JSON.
- `references/provider-capabilities.md` only when a Livepeer provider call is
  requested.
- `references/source-adapters.md` only when a media source path or URI needs
  normalization.
- `references/output-files.md` only when a command result includes
  separate output files to retrieve.
- `references/recovery.md` when a JSON command fails.

## Availability Loop

Use this order when the user asks for a Livepeer capability that may or may
not have a typed block.

1. Discover the catalog and gap list:

   ```bash
   livepeer-roboflow search --offline --json
   livepeer-roboflow search --offline --capability livepeer-example/hello-world --json
   ```

   Read `result.coverage_summary`, `result.advertised_gaps` when populated,
   and each item's `coverage_status`, `interface_profile`, and
   `catalog_access`.

2. Prefer a typed block when one exists:

   ```bash
   livepeer-roboflow blocks --origin livepeer --search text-completion --json
   livepeer-roboflow describe-block roboflow_livepeer_blocks/livepeer_text_completion@v1 --json
   livepeer-roboflow build text-completion-single-block --output workflow.json --json
   livepeer-roboflow validate workflow.json --json
   ```

   Use the exact input and output names from `describe-block`.

3. When a generic profile escape hatch is the right fit, use the Gateway call
   block with catalog values. Example step for the verified
   `vllm/qwen3-coder-30b` profile:

   ```bash
   livepeer-roboflow search --offline --offering vllm-qwen3-coder-30b-sdk-canary --json
   livepeer-roboflow describe-block roboflow_livepeer_blocks/livepeer_gateway_call@v1 --json
   livepeer-roboflow validate qwen-generic.workflow.json --json
   livepeer-roboflow run --workflow qwen-generic.workflow.json --provider gateway_sdk --timeout-seconds 10 --json
   ```

   ```json
   {
     "type": "roboflow_livepeer_blocks/livepeer_gateway_call@v1",
     "name": "qwen_raw",
     "app": "vllm/qwen3-coder-30b",
     "request_path": "/v1/chat/completions",
     "payload": {
       "model": "qwen3-coder-30b",
       "messages": [
         {
           "role": "user",
           "content": "Reply with OK."
         }
       ],
       "max_tokens": 2,
       "temperature": 0
     }
   }
   ```

   Run live only when `catalog_access.executable` is true for the selected
   provider; otherwise return the reason.

4. If the profile should become a reusable typed block, author it in an
   external `WORKFLOWS_PLUGINS` package. Minimal profile-backed example:

   Create `qwen_profile_plugin/__init__.py` from
   `references/authoring-cookbook.md#external-profile-plugin`, using the
   `vllm/qwen3-coder-30b` app, `/v1/chat/completions` request path, and
   `openai.chat-completions@v1` profile from catalog output.

   Create `qwen-profile.workflow.json`:

   ```json
   {
     "version": "1.0",
     "inputs": [
       {
         "type": "WorkflowParameter",
         "name": "prompt",
         "default_value": "Reply with OK."
       }
     ],
     "steps": [
       {
         "type": "qwen_profile_plugin/qwen_profile_completion@v1",
         "name": "qwen",
         "prompt": "$inputs.prompt",
         "max_tokens": 2
       }
     ],
     "outputs": [
       {
         "type": "JsonField",
         "name": "text",
         "selector": "$steps.qwen.text"
       },
       {
         "type": "JsonField",
         "name": "provider",
         "selector": "$steps.qwen.provider_metadata"
       }
     ]
   }
   ```

   ```bash
   export PYTHONPATH="$PWD:${PYTHONPATH:-}"
   export WORKFLOWS_PLUGINS=qwen_profile_plugin
   livepeer-roboflow blocks --search qwen-profile --json
   livepeer-roboflow describe-block qwen_profile_plugin/qwen_profile_completion@v1 --json
   livepeer-roboflow validate qwen-profile.workflow.json --json
   livepeer-roboflow run --workflow qwen-profile.workflow.json --provider gateway_sdk --timeout-seconds 10 --json
   ```

## Handoff

Return the workflow path or identifier, provider only when one was used, input
overrides, final `state`, `result.outputs`, hashes when present, and any
remaining external action needed for credentials or source access.
