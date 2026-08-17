# PyPI Publication Draft

Status: prepared, not published. Approval and the final distribution name are
required.

## Release inputs

- Source repo: `livepeer-workflow-kit`
- Current internal distribution: `roboflow-livepeer-blocks`
- Final distribution: `<approved-distribution-name>`
- Python requirement: `>=3.11`
- Required contents: block plugin, CLI, workflow packs, exported schemas,
  golden workflows, and bundled skills

## Approved-release procedure

1. Obtain the final product/distribution name and explicit publishing approval.
2. Update package metadata and plugin metadata together; do not create a
   provisional external name.
3. Run all cumulative gates and require `cumulative_ok=true`.
4. Build in a clean environment:

   ```bash
   python3 -m build
   python3 -m twine check dist/*
   ```

5. Install the wheel into a clean environment with stock `inference`; validate
   CLI help, both bundled skills, schemas, packs, and golden workflows.
6. Record artifact filenames, byte sizes, and SHA-256 checksums.
7. Upload only after a human confirms the destination and version.

No token, repository URL, or upload command containing credentials belongs in
the repo or gate evidence.
