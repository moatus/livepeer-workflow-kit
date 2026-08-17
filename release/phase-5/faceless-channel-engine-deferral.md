# Faceless Channel Engine — Conditional Deferral

Status: deferred; no skill is shipped or advertised.

The current platform can discover individual text, image, speech, and media
capabilities, but it does not yet prove the recurring scheduled-production
contract end to end. A skill today would imply reliability, scheduling,
cost-bounded generation, and publication behavior that has not passed T2/T3.

Create the skill only after all of these triggers are executable:

1. Foundation discovery exposes reviewed API profiles and currently observed
   offerings for script generation, image generation, speech, and assembly.
2. The approval-gated Storyboard block completes its own live, budget-capped
   evidence, never auto-confirms Storyboard's cost gate, and returns any
   confirmation handoff to the caller.
3. A typed recurring-production recipe owns scheduling, idempotency, durable
   state, per-episode budgets, and failure recovery.
4. T2 proves the full real-network generation and assembly loop.
5. A fresh isolated T3 evaluator succeeds from the packaged skill alone.
6. External publishing remains a checksummed prepared handoff until separately
   approved.

Until then, agents may compose approved one-shot primitives explicitly, but the
product must not present them as a recurring channel engine.
