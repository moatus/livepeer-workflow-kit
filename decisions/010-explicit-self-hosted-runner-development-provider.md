# Decision 010 — Explicit Self-Hosted Runner Provider for Development

## Context

The two production provider paths, `endpoint` and `gateway_sdk`, require a
working Livepeer-backed data plane. During a network outage or before a remote
runner is provisioned, agents still need to exercise the real capability
adapter, Roboflow block, CLI envelope, and bounded media request end to end.

Treating an already-running local runner as `endpoint` would be misleading:
there is no Livepeer routing, payment, or settlement. Automatically falling
back to it would also violate the product's explicit-provider rule.

## Options

1. Stop all end-to-end development whenever the Livepeer data plane is
   unavailable.
2. Route a local runner through `endpoint` and distinguish it only in prose.
3. Add an explicit `runner` development provider that consumes an
   already-running URL and is mechanically ineligible for T2 evidence.

## Choice

Choose option 3.

- `endpoint` and `gateway_sdk` remain the only production provider paths.
- `runner` is an explicit T0/T1 development provider. It resolves an
  already-running service from `runners.toml`, performs no discovery,
  reservation, payment, or settlement, and never silently falls back to or
  from another provider.
- The initial direct surface is bounded image understanding:
  `analyze --provider runner` accepts exactly one raster image, at most
  512 pixels per side and 1 MiB, with `max_total_units=1`.
- Product code, evidence producers, and gates never launch the model
  container. A developer or operator may start one explicitly outside the
  test/gate path and supply its URL.
- Normalized results identify `provider=runner` and include
  `execution_mode=self_hosted`, `payment_handling=none`, `testing_tier=T1`,
  and `t2_eligible=false`.
- Self-hosted evidence lives under `gates/development/`. Phase gates reject it
  wherever paid Livepeer T2 evidence is required.

## Consequences and verification

- Development can continue through the actual image client and stable JSON CLI
  while the Livepeer data plane is unavailable.
- Passing self-hosted tests proves adapter, schema, request-cardinality, and
  result-envelope behavior. It does not prove catalog compatibility, network
  routing, payment, settlement, or a roadmap phase exit.
- A future production provider expansion requires a separate decision. This
  decision does not turn arbitrary local runners into a supported production
  deployment mode.

## Governing text amended

- `../proposal/livepeer-agent-media-roadmap.md`: provider layer, T1 boundary,
  and cross-cutting decisions.
- `../proposal/livepeer-agent-media-product-spec.md`: production provider
  scope and development-provider boundary.
- `../proposal/livepeer-agent-media-product-overview.md`: architecture and
  image-understanding boundary.
