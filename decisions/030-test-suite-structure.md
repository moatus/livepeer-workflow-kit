# Decision 030 — Test Suite Structure

Date: 2026-08-23

## Status

Accepted.

## Context

The pytest suite already separates module behavior, product contracts, and
local integration coverage in naming and conventions, but the structure is not
yet physical. SPEC 006 records that strategy and defines a phased migration
that starts with shared support infrastructure and marker wiring before any
test files move.

## Decision

Adopt the Test Suite Structure Specification
(`docs/specifications/006-test-suite-structure.md`) as the repository's
pytest-suite organization plan.

Phase 1 is authorized to add `tests/support/`, register tier markers, and wire
tier detection without moving tests or changing existing assertions. Later
phases must keep the same collected behavior except for explicitly accounted
renames or merges.

This decision does not authorize paid/live pytest coverage, network-reaching
tests, assertion rewrites, edits under `references/`, or new workflow runtime
entrypoints.

## Consequences

Contributors can select tiers by path or marker as migration proceeds. Shared
loopback infrastructure has a canonical home, and integration-tier egress
guarding becomes part of the suite structure rather than a per-file convention.
