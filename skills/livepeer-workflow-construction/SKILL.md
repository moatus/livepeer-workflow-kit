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
is already configured; run with `--provider gateway_sdk` only when Gateway SDK
access is configured and include `--max-price-wei POSITIVE_INTEGER` as the
command-wide native authorization maximum. Use `--timeout-seconds DECIMAL` to
bound Livepeer provider work.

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

## Handoff

Return the workflow path or identifier, provider only when one was used, input
overrides, final `state`, `result.outputs`, hashes when present, and any
remaining external action needed for credentials or source access.
