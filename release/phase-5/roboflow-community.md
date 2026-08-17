# Roboflow Community Publication Draft

Status: prepared, not posted.

## Proposed publication set

- pip-installable `roboflow_livepeer_blocks` plugin
- source-agnostic image-input golden workflows
- Meeting Memory as the live-session technical demo
- Auto-Clipper as the captioned-shorts flagship
- `storyboard-approved-recipe` as an approval-gated content-generation example

## Required claims

- Workflows run through stock installed Roboflow inference.
- Workflow JSON contains no media source or audio-capture blocks.
- Livepeer selects and pays for remote media capabilities.
- Session audio, source resolution, lifecycle, budgets, events, and artifacts
  are runtime concerns outside the portable graph.
- Storyboard generation requires explicit execution approval, never
  auto-confirms Storyboard's cost gate, and never publishes externally.

## Pre-post checklist

Validate golden checksums, install the wheel in a clean environment, run the
portable workflows with stock `InferencePipeline`, and obtain external posting
approval. Do not link a package or registry entry until that artifact has
actually been published.
