# Roboflow Community Publication Draft

Status: prepared, not posted.

## Proposed publication set

- pip-installable `roboflow_livepeer_blocks` plugin
- source-agnostic image-input golden workflows
- Meeting Memory as the live-session technical demo
- Auto-Clipper as the captioned-shorts flagship
- Storyboard remains quarantined from publication until runtime/driver binding
  is complete

## Required claims

- Workflows run through stock installed Roboflow inference.
- Workflow JSON contains no media source or audio-capture blocks.
- Livepeer selects and pays for remote media capabilities.
- Session audio, source resolution, lifecycle, budgets, events, and artifacts
  are runtime concerns outside the portable graph.
- Storyboard is not default registered, catalog advertised, or shipped as a
  golden workflow in this release draft.

## Pre-post checklist

Validate golden checksums, install the wheel in a clean environment, run the
portable workflows with stock `InferencePipeline`, and obtain external posting
approval. Do not link a package or registry entry until that artifact has
actually been published.
