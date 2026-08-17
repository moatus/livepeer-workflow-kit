# Installed-Stock Self-Hosted Vision Development Gate

This non-authoritative T1 gate runs a generated one-frame, 160×120 video
fixture through the portable `screen-understanding` workflow using an installed
stock Roboflow `InferencePipeline` and an installed kit wheel.

The model receives exactly one extracted image. The script never starts a
container and the evidence never receives paid/T2 credit.

```bash
env -u PYTHONPATH /path/to/stock-venv/bin/python \
  scripts/run_self_hosted_stock_workflow_evidence.py
python3 gates/development/self-hosted-stock-workflow/run.py
```
