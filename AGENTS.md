# AGENTS.md — livepeer-workflow-kit

A stock-Roboflow application plus an additive Livepeer block plugin. Roboflow
owns workflow semantics and execution through finite stock `ExecutionEngine`
and long-lived stock `InferencePipeline` hosts; Livepeer blocks add media/AI
capabilities behind two providers. The normative target design is the runtime
convergence specification at
`docs/specifications/001-gateway-sdk-block-runtime-refactor.md`, authorized by
`decisions/021-runtime-convergence.md` and amended by
`decisions/028-stock-inference-pipeline-host.md`. Persistent capability
sessions and optional synchronized-media composition are governed by
`decisions/029-streaming-capability-sessions-and-media-coordination.md` and
`docs/specifications/004-streaming-capability-sessions.md` plus
`docs/specifications/005-synchronized-media-ingress.md`.

Status: converged on the two stock workflow hosts. The supported execution
paths are finite `run` through Roboflow `ExecutionEngine` and streaming
`stream` through Roboflow `InferencePipeline`; phase gates and historical
evidence remain context only and are not product entrypoints.

## Boundaries

- Native-only workflows run pure stock Roboflow: no Livepeer configuration,
  runtime, validation, or budget touches them, and results are identical with
  the plugin installed or absent.
- Mixed graphs run under stock Roboflow; only Livepeer blocks use the single
  injected `LivepeerRuntime` created once per run.
- Dependency direction: block → driver → transport. Transports never branch on
  task, block, model, or application names. Blocks never construct providers
  or read credentials.
- `RunLimits` is a wallet and a clock (deadline, cancellation, max_price_wei,
  authorized counter). Its inventory is closed; extending it requires a spec
  amendment.
- Public providers: exactly `endpoint` and `gateway_sdk`.
- One executor, one runtime/provider factory, one block source of truth
  (`load_blocks()` plus manifests). No pack/recipe/session alternate runtimes.
  Applications (auto-clipper, live media) import the core; the core never
  imports applications.
- Persistent capability sessions are provider/runtime resources selected by
  reviewed interface profiles. They are not workflow hosts or per-frame block
  state. Synchronized A/V policy and timeline joining stay in the optional
  live-media application; the core `stream` command remains video-only.
- Workflow JSON holds workflow decisions only — never credentials, providers,
  budgets, sessions, testing tiers, or evidence fields.
- Do not add phase gates, evidence schemas, recorded-provider modes,
  application recipes, or an MCP server during convergence.

## Safety

- `gateway_sdk` execution accepts optional `--max-price-wei`; absence means
  unlimited SDK execution bounded by account allowance and timeout. A requested
  ceiling fails closed when SDK spend controls are unavailable. Never print,
  echo, commit, or persist credentials; the CLI auto-loads the nearest `.env`
  (see `.env.example`).
- `validate` is static: no network, no provider construction, no budget.
- Paid/live provider calls are explicit manual operations, never ordinary
  tests. Model runners are remote already-running services; never launch model
  containers from tests or product code.
- Never edit `references/` (vendored roboflow-inference / raspberry_ninja);
  imports from a checkout do not count as installed-stock Roboflow proof.
- Preserve dirty/untracked work; commit in small focused chunks.

## Commands

```bash
python3 -m pip install -e .
python3 -m pytest -q tests
python3 -m compileall -q livepeer_roboflow roboflow_livepeer_blocks
python3 -m livepeer_roboflow capabilities --json
python3 -m livepeer_roboflow validate <pack-or-workflow.json> --json
```

When a user invokes the workflow skill, follow
`skills/livepeer-workflow-construction/SKILL.md`.

Phase/gate/milestone history lives in git history, `decisions/`, and `gates/`
— it is context, not current instruction.
