# Test Suite Structure Specification

Status: Accepted — authorized by Decision 030 on 2026-08-23; amended by
Decision 031 on 2026-08-24
Related decisions: Decision 015 — Proportional Rigor, Decision 021 — Runtime
Convergence, Decision 028 — Stock InferencePipeline Host, Decision 030 — Test
Suite Structure, Decision 031 — Pytest Timeout and Parallel Execution Plugins
Related specifications: 001 (runtime convergence), 003 (stock inference
pipeline), 004 (streaming capability sessions)
Scope: layout, naming, tiering, shared infrastructure, and hermeticity rules
for the pytest suite under `tests/`; excludes `references/` (vendored, never
edited) and `workflow-packs/*/tests` (pack-local)

## 1. Purpose

The suite already follows a real strategy: module-mapped unit tests, contract
tests that encode the AGENTS.md boundaries as executable assertions, and
hermetic loopback integration tests. That strategy lives only in file naming
and tribal knowledge. This specification makes it physical so that:

1. A contributor can tell a test's tier, cost, and blast radius from its path.
2. Fast feedback is selectable (`pytest tests/unit`) without running loopback
   servers or SDK integration.
3. Shared fakes have one home instead of ~80 per-file copies that drift from
   each other and from the real transports.
4. Hermeticity guarantees that today exist in one file (the loopback egress
   guard) protect every test in the tier that needs them.

This specification changes where tests live and how they share code. It does
not change what any test asserts. Migration must never weaken an assertion.

## 2. Tier Taxonomy

The suite has exactly three tiers, expressed as directories:

```text
tests/
  conftest.py          # marker wiring, tier-wide fixtures
  support/             # importable shared test infrastructure (§4)
  fixtures/            # recorded data files (§6)
  unit/                # tier 1
  contract/            # tier 2
  integration/         # tier 3
```

There is no paid/live tier. Per AGENTS.md, paid or live provider calls are
explicit manual operations and must never appear in the pytest suite, in any
tier.

### 2.1 `tests/unit/` — module-mapped behavior tests

- One test file per source module, named `test_<module>.py`, mirroring the
  package: `tests/unit/roboflow_livepeer_blocks/`,
  `tests/unit/livepeer_roboflow/`.
- Every non-trivial source module must have a mapped unit test file. Current
  known gaps (`framework.py`, `streaming.py`) must be either covered or
  explicitly recorded in `docs/deferred-findings.md`.
- Constraints: no sockets, no servers, no subprocesses that reach the
  network, no real SDK. Filesystem via `tmp_path`; environment via
  `monkeypatch` only. A unit test file must be runnable alone in under a few
  seconds.

### 2.2 `tests/contract/` — invariant and surface tests

Tests whose subject is a promise rather than a module. These are the
executable form of the AGENTS.md boundaries and the governing specifications,
and they are named for the promise they pin:

- `test_public_surface.py` — exported API excludes retired machinery.
- `test_cli_contract.py` — CLI JSON schema and verb surface.
- `test_schemas_contracts.py` — descriptor/event/artifact envelopes.
- `test_native_parity.py` — native-only graphs run pure stock Roboflow,
  byte-identical with the plugin installed or absent.
- `test_provider_parity.py` — `endpoint` and `gateway_sdk` behavioral parity.
- `test_golden_workflows.py` — golden workflow JSON remains valid and stable.
- `test_skill_contract.py` — bundled skill matches the shipped surface.

Rules:

- A contract test must state the governing document (specification section,
  decision, or AGENTS.md boundary) in its module docstring.
- Contract tests may use subprocess CLI invocation and static analysis (as
  today) but inherit the unit tier's no-network constraint.
- When a change breaks a contract test, the fix is to change the governing
  document first or the change itself — never to silently rewrite the
  contract test to match new behavior.

### 2.3 `tests/integration/` — hermetic multi-component tests

Tests that wire real components together across process or socket
boundaries while remaining fully local:

- Loopback `aiohttp`/HTTP servers standing in for gateways and runners.
- Real `livepeer_gateway` SDK against loopback transports (guarded by
  `pytest.importorskip`).
- Stock Roboflow `ExecutionEngine` / `InferencePipeline` end-to-end runs.
- Streaming capability session lifecycles (specification 004).

Rules:

- The loopback egress guard (currently private to the SDK milestone tests)
  moves to `tests/support/` and is applied as an autouse fixture for the
  entire tier: any connection attempt to a non-loopback address fails the
  test. This converts today's per-file discipline into a tier guarantee.
- Optional heavy dependencies are `importorskip`, and every skip must carry a
  reason string; hidden skips are defects (see git history:
  "surface hidden skip in plugin loading test").
- Model runners are remote already-running services; tests never launch model
  containers (AGENTS.md).

### 2.4 Markers

Register in `pyproject.toml`:

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
timeout = 120
timeout_method = "thread"
markers = [
  "unit: hermetic module-mapped tests (no sockets, no subprocess network)",
  "contract: executable invariants pinned to a governing document",
  "integration: loopback multi-component tests",
]
```

`tests/conftest.py` applies the marker matching each test's tier directory
automatically, so selection works by path (`pytest tests/unit`) and by marker
(`pytest -m "not integration"`) without per-file annotations. Unknown markers
are errors (`--strict-markers`).

The default command remains `python3 -m pytest -q tests` and continues to run
every tier under the default per-test timeout; tiering adds selectability, not
a smaller default. With the optional test dependencies installed,
`python3 -m pytest -q -n auto tests` is the supported fast local full-suite
path. The repository caps xdist's auto worker count at 16 by default to avoid
high-concurrency import pressure on the current Roboflow stack; explicit
`-n N` and `PYTEST_XDIST_AUTO_NUM_WORKERS` remain available for local tuning.
Parallel execution is not placed in `addopts` so the default command continues
to work in environments that have pytest but have not installed the optional
test extra.

## 3. Naming

- Test files are named for current behavior, never for project history.
  Prohibited name forms: milestone tags (`_m3`, `_m5`), phase tags, version
  suffixes (`_v2`), and internal codenames. Existing offenders
  (`test_gateway_sdk_m3.py`, `test_gateway_sdk_m5_diagnostic.py`,
  `test_ingest_v2.py`, `test_moatus_external_workflows_plugin.py`) are
  renamed or merged during migration, continuing the rename already begun in
  git history.
- `test_ingest.py` and `test_ingest_v2.py` merge into the module-mapped
  files for their actual subjects; two files for one module's eras is drift,
  not tiering.
- Test function names state the expected behavior
  (`test_native_workflow_ignores_livepeer_env`), matching the suite's
  existing dominant style.

## 4. Shared Infrastructure

`tests/support/` is an importable package (with `__init__.py`, imported as
`tests.support` via the existing `pythonpath = ["."]`) holding the canonical
copies of infrastructure currently duplicated per file:

- `fakes.py` — the fake gateway/HTTP/transcription clients and transports.
  One canonical fake per real interface. A fake's constructor signature and
  method surface must track the real interface it doubles; when a driver or
  transport interface changes, the fake changes in the same commit.
- `loopback.py` — the aiohttp loopback server harness and the egress guard.
- `paths.py` — repository-root/path helpers used by moved tests that need
  fixture or project files outside their tier directory.
- `workflows.py` — builders for minimal native, mixed, and invalid workflow
  JSON documents.

Rules:

- `tests/support/` contains no assertions and no tests.
- Hand-rolled fakes remain the norm; `MagicMock` stays out of the suite. A
  fake used by two or more files must live in `support/`; a fake used by one
  file may stay local to it.
- `conftest.py` stays thin: marker wiring and tier-wide fixtures only.
  Fixtures specific to one tier live in that tier's own `conftest.py`.
- Product code must never import from `tests/`.

## 5. File Size and Splitting

- Soft ceiling of ~800 lines per test file. Files above it are split along
  behavior seams, not arbitrarily: `test_stock_inference_pipeline.py`
  (~2,800 lines) splits by lifecycle stage (host construction, frame
  scheduling, EOF/teardown); `test_block.py` (~1,600 lines) splits by block
  family (audio, VDO.Ninja sessions, screen/vision, output).
- A split must be a pure move of test functions plus their imports; test
  bodies do not change in a splitting commit.

## 6. Fixtures and Recorded Data

- `tests/fixtures/` holds recorded JSON data only (discovery snapshots,
  sanitized capability catalogs, golden workflows). No Python.
- Every recorded file keeps its capture date in the filename (current
  convention) and must be sanitized: no credentials, wallet addresses, or
  live endpoints, consistent with the AGENTS.md credential rule.
- A test that depends on a recorded snapshot must assert on structure it
  actually needs, so a snapshot refresh is a data change, not a test rewrite.

## 7. Coverage

- Add `pytest-cov` as an optional dev dependency with source scoped to the
  two shipped packages. Coverage is informational — no gate percentage —
  but the report is the mechanism that keeps §2.1's "every module mapped"
  rule honest.
- `references/` and vendored code are excluded from coverage entirely.

## 8. Migration Plan

Migration is mechanical and history-preserving, in this order, each step a
small focused commit (AGENTS.md):

1. Create `tests/support/`, move the egress guard and loopback harness into
   it, and wire `conftest.py` markers. No test moves yet; suite stays green.
2. `git mv` files into `unit/`, `contract/`, `integration/` per §2. Import
   paths inside tests are unchanged (tests import product code, not each
   other), so this is rename-only.
3. Deduplicate fakes into `support/fakes.py`, one interface per commit,
   deleting the per-file copies as each canonical fake lands.
4. Apply §3 renames and merges (`_m3`, `_v2`, codenames).
5. Apply §5 splits to the oversized files.
6. Add coverage config and record or close the `framework.py` /
   `streaming.py` gaps.

At every step `python3 -m pytest -q tests` must pass with the same collected
test count (± tests explicitly merged in step 4, accounted for in the commit
message). A migration commit never edits an assertion.

## 9. Non-Goals

- No tox/nox matrix, CI pipeline design, or coverage gate — out of scope.
- No rewrite of test content, mocking philosophy, or assertion style; the
  existing pytest + `monkeypatch` + hand-rolled-fakes idiom is affirmed as
  the standard.
- No new test frameworks, plugins beyond `pytest-cov`, `pytest-timeout`, and
  `pytest-xdist`, or property-based testing mandates.
- No paid/live test tier, recorded-provider replay modes, or evidence
  machinery in the suite (Decision 021 boundaries apply to tests as to
  product code).
