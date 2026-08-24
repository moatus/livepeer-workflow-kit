# Decision 031 — Pytest Timeout and Parallel Execution Plugins

Date: 2026-08-24

## Status

Accepted.

## Context

The pytest suite has grown large enough that serial execution on a 22-core
machine takes many minutes, and a recent run exposed a hang defect in an
untimed thread wait. SPEC 006 previously prohibited pytest plugins beyond
`pytest-cov`, which blocks the least invasive suite-level safeguards for this
problem.

## Decision

Amend the Test Suite Structure Specification
(`docs/specifications/006-test-suite-structure.md`) to permit
`pytest-timeout` and `pytest-xdist` as test-suite plugins.

`pytest-timeout` is authorized as a default per-test ceiling with the thread
method so a hung wait fails the responsible test instead of consuming a whole
suite run. The default ceiling is intentionally generous and must remain above
known legitimate slow tests.

`pytest-xdist` is authorized for local parallel full-suite execution. The
supported fast path is `python3 -m pytest -q -n auto tests`. Parallel execution
is not placed in `addopts` because the repository keeps pytest plugins in the
optional test dependency extra, and the default command should not fail in a
base editable install that has pytest but has not installed that extra.

This decision does not authorize new test tiers, paid/live pytest calls,
weaker assertions, edits under `references/`, or changing test semantics to
fit parallelism.

## Consequences

Hung tests fail with actionable timeout diagnostics. Contributors can use all
available cores for full-suite feedback after installing the test extra, while
the long-standing `python3 -m pytest -q tests` command remains valid.
