# Decision 015 — Proportional Rigor, Severity-Gated Acceptance, And Tracer-Bullet Sequencing

## Context

The Gateway SDK Primary orchestration (M0–M5, 2026-08-16) showed that the
workspace's gate/evidence rules define floors but no ceilings, so diligent
agents ratchet rigor until reviewers find zero findings of any severity.
Observed costs in one day:

- Correction/review rounds triggered by low-severity advisories, including one
  hardening round self-initiated after a SATISFIED verdict.
- Exhaustive adversarial enumerations (a 1,020-variant credential-key matrix,
  exact-boundary clock batteries) added to the permanent test suite, which grew
  from ~858 to ~2,200 tests in one day.
- Per-milestone byte-level hash bindings over shared orientation docs and
  rebuilt artifacts that cascade-invalidate earlier evidence: M4 spent a full
  correction cycle refreshing M1–M3 bindings its own legitimate rebuild had
  gone stale.
- The first live product-surface attempt was deferred roughly eight hours of
  offline breadth-first work; when attempted, it immediately surfaced
  integration defects no offline coverage could reveal (candidate price
  collapsed to a boolean, a USD ceiling unenforceable against wei pricing,
  first-compatible rather than uniquely-cheapest selection, a discarded
  diagnostic emitting an empty result).

The product goal — agents authoring stock Roboflow flows that execute on
Livepeer through the SDK — is served by clean, working functionality with
honest spend/network evidence, not audit-grade ceremony on a pre-release kit
with a capped test account.

## Choice

1. **Severity-gated acceptance.** Only defects that (a) falsify recorded
   evidence, (b) create real spend or credential exposure, or (c) break the
   product contract may block a milestone or trigger a correction round.
   Reviewers must classify every finding against this gate. All lesser
   findings are appended to `docs/deferred-findings.md` alongside the
   accepting verdict and are addressed as scheduled work, not as new review
   rounds.
2. **Terminal verdicts.** A SATISFIED review verdict closes the milestone. No
   self-initiated hardening rounds after acceptance.
3. **Bounded iteration.** At most two correction/review cycles per milestone.
   If blocking defects remain after the second cycle, stop and escalate to the
   human with a tradeoff summary instead of iterating further.
4. **Tracer-bullet sequencing.** Any provider or integration effort must reach
   one minimal real end-to-end call through the product surface as early as
   the spend policy allows. Offline hardening beyond direct contract tests is
   post-proof work, prioritized by what the live path revealed. Breadth-first
   offline milestones must not be inserted ahead of the first live proof.
5. **Representative adversarial tests.** The permanent suite asserts product
   behavior with representative adversarial cases. Exhaustive enumerations
   belong in reviewer probe scripts outside the repository, not in the suite.
6. **Evidence economy.** Fact-ID/evidence artifacts are reserved for claims
   about spend, network activity, and external state; internal invariants are
   what tests are for. New evidence must not byte-bind orientation docs
   (`AGENTS.md`/`CLAUDE.md`), shared specs, or artifacts that later milestones
   must legitimately rebuild — bind the repository commit instead, or bind
   final artifacts once at the end of a milestone ladder. Existing bindings
   are refreshed when legitimately invalidated, not expanded.
7. **Proportionality.** Hardening effort must be proportional to the value at
   risk. Defensive depth beyond the severity gate is scheduled backlog work,
   not a default.

Nothing in this record weakens fail-closed spend behavior, credential
handling, zero-retry/no-fallback execution, the hard spend cap, or any
product contract. It bounds process ceremony, not safety.

## Amendment Boundary

The kit's `CLAUDE.md`/`AGENTS.md` are byte-bound by the M4 gate and the
gateway SDK integration spec by the M5 readiness gate of the in-flight
orchestration. To avoid invalidating live evidence mid-run — itself an
instance of rule 6 — the matching text is folded into those three files at
their next legitimate binding refresh. Until then, this record and the
workspace-root `CLAUDE.md`/`AGENTS.md` carry the authoritative wording.

## Consequences

- Reviews stay adversarial, but verdicts flip only on the severity gate;
  reviewer advisories become durable backlog entries instead of new cycles.
- Milestone ladders reach live product-surface proof sooner, and offline
  hardening is guided by observed integration reality.
- Suite growth slows to behavior-bearing tests; evidence churn from cascading
  hash bindings stops for new work.
- Previously accepted milestones (M0–M4) and their recorded evidence are
  unaffected.
