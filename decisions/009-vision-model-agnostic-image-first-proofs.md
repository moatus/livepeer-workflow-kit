# Decision 009 — Vision Is Model-Agnostic; T2 Vision Proofs Are Image-First

## Context

Earlier governance and runbooks named `florence-2-runner`/Florence-2 as the
"canonical vision runner." That framing tied the product's `openai:vision`
capability to one model, even though the vision capability is served by a
remote, orchestrator-hosted Livepeer endpoint that can front any vision model
the catalog advertises.

Two problems follow from a single-model canonical claim:

- It contradicts the model-agnostic capability-adapter design, where Roboflow
  decides the workflow and Livepeer decides where/how media capabilities run.
- It invited heavy video inference as a vision proof. The first Auto-Clipper
  live T2 attempt timed out after 900 seconds while the paid vision data plane
  processed a single sampled frame; multi-frame or video-scale vision proofs
  amplify that cost and blast radius with no added governance value, since the
  portable graphs are already `image`-input.

The vision path already runs as a portable stock-Roboflow `image`-input graph.
The canonical workflows never require video-scale vision inference to prove the
product contract.

## Options

1. Keep Florence-2 as the canonical vision runner/model reference.
2. Make vision model-agnostic but continue to allow multi-frame or video-scale
   vision proofs at T2.
3. Make vision model-agnostic AND require every T2 vision proof to be
   image-first: exactly one small image or one extracted frame, never heavy
   video inference.

## Choice

Choose option 3.

- No single model is canonical for vision. `florence-2-runner` is one reference
  implementation of the `openai:vision` capability, not the definition of it.
  Governance names the semantic image-understanding task and the advertised
  capability/offering pair, not a specific model or fixed capability ID.
  An explicitly multimodal offering may therefore satisfy the task; a
  text-only chat model or image-generation offering may not.
- Every T2 vision proof is image-first: exactly one small image or one
  extracted frame per proof. The model input is capped at 512 pixels per side
  and 1 MiB, the paid job/unit ceiling is exactly one, and the evidence must
  state that no video payload was uploaded. Heavy video inference is never
  used to prove the vision capability.
- The vision runners remain remote, orchestrator-hosted Livepeer endpoints
  consumed by URL; nothing here spins up model containers locally.
- Catalog behavior is unchanged and still fails closed: when no configured
  catalog resolves a vision offering, the surface reports the explicit
  LOC/local fallback or `unknown`/`stale` state and never borrows evidence from
  another path.

## Consequences and verification

- Docs, runbooks, and workspace/kit `AGENTS.md`/`CLAUDE.md` drop
  "canonical Florence" language in favor of model-agnostic vision plus the
  image-first proof rule. Historical evidence records are unchanged; they
  already used a single extracted frame.
- Provider selection, evidence producers, executable gates, tests, and example
  evidence enforce the model-agnostic single-image contract. Historical
  evidence remains immutable and does not pass a hardened gate unless it
  already carries the required cardinality, size, unit-cap, and no-video
  fields.
- No paid call, Roboflow edit, or external publication is performed by this
  change.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`: prior-work status, provisioning
  checklist, T2 vision-proof rule, and cross-cutting decisions.
- `../proposal/livepeer-agent-media-product-spec.md`: vision capability usage
  and runner-repo roles.
- `../proposal/livepeer-agent-media-product-overview.md`: Livepeer capability
  descriptions.
