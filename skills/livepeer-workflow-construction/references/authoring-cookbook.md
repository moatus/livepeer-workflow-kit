# Authoring Cookbook

Build portable Roboflow workflow JSON through installed resources and catalog
schemas.

## Start From an Installed Resource

```bash
livepeer-roboflow list --json
livepeer-roboflow build text-completion-single-block --output workflow.json --json
livepeer-roboflow validate workflow.json --json
```

Use the `workflow_path` returned by `build` when chaining commands in a
script. Use `eject` when a selected pack explicitly supports editable export.

## Author From Catalog Schemas

1. Run `blocks --json` and choose canonical discriminators.
2. Run `describe-block BLOCK_TYPE --json` for every block you place or edit.
3. Declare workflow inputs as standard Roboflow `inputs[]`.
4. Use selectors that match the selected blocks' declared output names.
5. Validate the JSON before running it.

Do not copy a block list into prompts or scripts. The installed catalog is the
source of truth.

## Graph Boundary

Keep these outside workflow JSON:

- provider choice and credentials
- Livepeer runtime limits
- local file acquisition and source process lifecycle
- output file storage outside declared workflow outputs

Native-only graphs should contain only stock or third-party Roboflow blocks.
Mixed graphs may add Livepeer task blocks, but the same JSON should run with a
different Livepeer provider without editing block inputs.

## Bounded Text Completion

The `text-completion-single-block` golden declares `prompt` as a
`WorkflowParameter` and exposes `text`, `result`, `usage`, and `events`.
Materialize it with `build`, validate the resulting path, then run it with a
provider option only because the graph contains a Livepeer block.

```bash
livepeer-roboflow build text-completion-single-block --output workflow.json --json
livepeer-roboflow validate workflow.json --json
livepeer-roboflow run --workflow workflow.json --input prompt='"Reply with OK."' --provider endpoint --json
```

Keep `max_tokens` within the schema range returned by `describe-block`.

## Output Selection

Workflow outputs should point to declared block outputs:

```json
{
  "type": "JsonField",
  "name": "text",
  "selector": "$steps.completion.text"
}
```

After `run`, read `result.outputs`; do not infer success from a partial log or
from a provider-specific nested field alone.
