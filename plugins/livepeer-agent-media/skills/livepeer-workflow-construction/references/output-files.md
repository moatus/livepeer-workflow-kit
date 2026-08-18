# Output Files

Most workflow runs return their values directly in `result.outputs`:

```bash
livepeer-roboflow run --workflow workflow.json --json
```

Use this reference only when a command result explicitly names a separate file
or retrievable output.

## Reading Run Output

For `run`, inspect:

- `result.state`
- `result.outputs`
- `result.workflow_sha256`
- `result.inputs_sha256`
- block-level provider metadata nested inside declared outputs, when present

Do not read repository paths or temporary directories unless the JSON result
points to them.

## Retrievable Files

When a command returns a file manifest or a named retrievable output, use the
corresponding CLI command shown in that result. Verify size and checksum when
the result provides them, and reject path traversal or unlisted paths.
