# Agent Plugin Registry Draft

Status: prepared, not registered. Approval and the final product name are
required.

Build the combined artifact locally:

```bash
python3 scripts/build_phase3_plugin.py --output-dir /tmp/livepeer-plugin-release
```

The submitted artifact must contain exactly one checked wheel plus:

- `livepeer-workflow-construction`
- `livepeer-auto-clipper`
- the stable `livepeer.cli.v1` launcher contract
- workflow packs, goldens, and exported schemas

Before an approved submission:

1. Require every cumulative gate to pass.
2. Re-run a fresh T3 evaluator from the exact archive.
3. Pin archive and wheel SHA-256 values in the release record.
4. Replace the unresolved name only with the approved final name.
5. Confirm no credential, session artifact, or repository checkout is bundled.

The registry entry must describe the CLI as the agent API. It must not claim an
MCP server exists.
