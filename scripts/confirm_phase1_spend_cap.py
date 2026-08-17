#!/usr/bin/env python3
"""Attach a non-secret hard-spend-cap confirmation to the Phase 1 LOC proof.

The LOC API used by the bounded inference proof does not expose account-policy settings.
Consequently this script does not infer or fabricate a cap.  An operator who has inspected
the approved Cloudspe/LOC test account must provide both an exact acknowledgement and a
non-secret audit/ticket/policy reference.  The existing evidence is then updated atomically.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVIDENCE = REPO_ROOT / "gates/phase-1/evidence/loc-paid-inference.json"
ACKNOWLEDGEMENT = "LOC_TEST_ACCOUNT_CAP_IS_CONFIGURED"
REFERENCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/#@ -]{7,159}$")


class ConfirmationError(ValueError):
    """The requested confirmation is unsafe or incomplete."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_reference(reference: str) -> str:
    value = str(reference).strip()
    lowered = value.lower()
    if (
        not REFERENCE_RE.fullmatch(value)
        or any(token in lowered for token in ("replace", "placeholder", "example"))
        or "pymth_live_" in lowered
        or "bearer " in lowered
        or "api_key" in lowered
        or "=" in value
    ):
        raise ConfirmationError(
            "confirmation reference must be a non-placeholder, non-secret audit/ticket/policy reference"
        )
    return value


def apply_confirmation(
    evidence: Mapping[str, Any],
    *,
    acknowledgement: str,
    reference: str,
    confirmed_at: str,
) -> dict[str, Any]:
    if acknowledgement != ACKNOWLEDGEMENT:
        raise ConfirmationError(f"acknowledgement must exactly equal {ACKNOWLEDGEMENT}")
    if evidence.get("scope") != "endpoint-capability-proof" or evidence.get("status") != "passed":
        raise ConfirmationError("input is not the passing Phase 1 LOC endpoint proof")
    if evidence.get("secret_free") is not True:
        raise ConfirmationError("input evidence is not marked secret-free")
    try:
        datetime.fromisoformat(str(confirmed_at).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ConfirmationError("confirmed_at must be an ISO-8601 timestamp") from exc
    value = json.loads(json.dumps(evidence))
    payment = value.setdefault("payment", {})
    if not isinstance(payment, dict):
        raise ConfirmationError("input payment evidence must be an object")
    payment["hard_spend_cap_configured"] = True
    payment["hard_spend_cap_confirmation"] = {
        "scope": "Cloudspe/LOC test account",
        "reference": _validate_reference(reference),
        "confirmed_at": confirmed_at,
        "method": "human_account_policy_review",
        "contains_secret": False,
    }
    return value


def confirmation_record(
    *,
    acknowledgement: str,
    reference: str,
    confirmed_at: str,
    recorded_before_network: bool,
) -> dict[str, Any]:
    """Build the non-secret confirmation embedded by a paid producer."""

    if acknowledgement != ACKNOWLEDGEMENT:
        raise ConfirmationError(f"acknowledgement must exactly equal {ACKNOWLEDGEMENT}")
    try:
        parsed = datetime.fromisoformat(str(confirmed_at).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ConfirmationError("confirmed_at must be an ISO-8601 timestamp") from exc
    if parsed.tzinfo is None:
        raise ConfirmationError("confirmed_at must include a timezone")
    if recorded_before_network is not True:
        raise ConfirmationError("confirmation must be recorded before any network call")
    return {
        "scope": "Cloudspe/LOC test account",
        "reference": _validate_reference(reference),
        "confirmed_at": confirmed_at,
        "method": "human_account_policy_review",
        "contains_secret": False,
        "recorded_before_network": True,
    }


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    parser.add_argument("--output", type=Path, help="default: update --evidence atomically")
    parser.add_argument("--confirmation-reference", required=True)
    parser.add_argument("--acknowledge", required=True, help=f"must equal {ACKNOWLEDGEMENT}")
    parser.add_argument("--confirmed-at", default=None, help="ISO-8601; default: current UTC")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        evidence = json.loads(args.evidence.read_text(encoding="utf-8"))
        if not isinstance(evidence, dict):
            raise ConfirmationError("input evidence must be a JSON object")
        updated = apply_confirmation(
            evidence,
            acknowledgement=args.acknowledge,
            reference=args.confirmation_reference,
            confirmed_at=args.confirmed_at or _utc_now(),
        )
        output = args.output or args.evidence
        _write_json_atomic(output, updated)
    except (OSError, json.JSONDecodeError, ConfirmationError) as exc:
        print(f"spend-cap confirmation refused: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "ok": True,
                "evidence": str(output),
                "hard_spend_cap_configured": True,
                "reference": updated["payment"]["hard_spend_cap_confirmation"]["reference"],
                "secret_free": True,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
