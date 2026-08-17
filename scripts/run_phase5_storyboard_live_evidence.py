#!/usr/bin/env python3
"""Produce bounded Phase 5 Storyboard evidence from an installed kit wheel.

The gate never runs this producer. The caller must provide explicit execution
approval, an approved expected endpoint, a spend limit, and a built wheel.
The block may submit and poll a creative job; it never confirms Storyboard's
separate cost gate and never calls a publishing route.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = (
    REPO_ROOT / "gates/phase-5/evidence/storyboard-live-e2e.json"
)
SCHEMA_VERSION = "livepeer.phase5_storyboard_live_e2e.v1"
_PLACEHOLDER_SUFFIXES = (".example", ".invalid", ".test")
_SUCCESSFUL_HANDOFFS = {"done", "partial", "awaiting_confirmation", "paused"}


class EvidenceError(RuntimeError):
    """The approved Storyboard run did not satisfy the evidence contract."""


InstalledRunner = Callable[..., Mapping[str, Any]]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _normalized_base_url(value: str) -> str:
    parsed = urlsplit(str(value).strip().rstrip("/"))
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise EvidenceError("Storyboard base URL must be credential-free http(s)")
    return parsed.geturl().rstrip("/")


def _validate_target(
    base_url: str,
    expected_base_url: str,
    *,
    allow_local: bool = False,
) -> str:
    target = _normalized_base_url(base_url)
    expected = _normalized_base_url(expected_base_url)
    if target != expected:
        raise EvidenceError("target does not equal the approved expected base URL")
    parsed = urlsplit(target)
    host = str(parsed.hostname or "").lower()
    if not allow_local:
        if parsed.scheme != "https":
            raise EvidenceError("live Storyboard evidence requires HTTPS")
        if (
            host in {"localhost", "127.0.0.1", "::1"}
            or host.endswith(_PLACEHOLDER_SUFFIXES)
        ):
            raise EvidenceError("placeholder and local Storyboard hosts are refused")
    return target


def _assert_reference(value: str, *, label: str) -> str:
    normalized = str(value).strip()
    if (
        len(normalized) < 8
        or "placeholder" in normalized.lower()
        or "example" in normalized.lower()
        or "replace" in normalized.lower()
    ):
        raise EvidenceError(f"a non-placeholder {label} reference is required")
    return normalized


def _assert_secret_free(value: Mapping[str, Any], *, secrets: Sequence[str]) -> None:
    encoded = json.dumps(value, sort_keys=True)
    for secret in secrets:
        if secret and secret in encoded:
            raise EvidenceError("evidence contains the configured Storyboard secret")
    lowered = encoded.lower()
    if re.search(r'"(?:api_key|authorization|token|secret)"\s*:', lowered):
        raise EvidenceError("evidence contains a secret-shaped field")
    if "bearer " in lowered or "-----begin " in lowered:
        raise EvidenceError("evidence contains credential-shaped content")


def _observed_cost_usd(job: Mapping[str, Any]) -> float | None:
    candidates: list[Any] = [
        job.get("total_usd"),
        job.get("cost_usd"),
    ]
    for key in ("cost_confirm", "cost", "usage"):
        nested = job.get(key)
        if isinstance(nested, Mapping):
            candidates.extend((nested.get("total_usd"), nested.get("cost_usd")))
    for candidate in candidates:
        if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
            return float(candidate)
    return None


def _internal_run(args: argparse.Namespace) -> int:
    """Execute after the wheel is installed into an isolated PYTHONPATH."""

    from roboflow_livepeer_blocks.storyboard import (
        LivepeerStoryboardContentGenerationV1,
        StoryboardEndpointAdapter,
    )

    recipe = json.loads(Path(args.recipe).read_text(encoding="utf-8"))
    if not isinstance(recipe, dict):
        raise EvidenceError("Storyboard recipe must be a JSON object")
    api_key = os.environ.get(args.api_key_env, "").strip()
    if not api_key:
        raise EvidenceError(f"missing Storyboard credential env {args.api_key_env}")

    raw_adapter = StoryboardEndpointAdapter(
        base_url=args.base_url,
        api_key=api_key,
    )
    request_count = 0

    def counted_request(
        method: str,
        path: str,
        payload: Mapping[str, Any] | None,
    ) -> Mapping[str, Any]:
        nonlocal request_count
        request_count += 1
        return raw_adapter._http_json(method, path, payload)

    adapter = StoryboardEndpointAdapter(
        base_url=args.base_url,
        api_key=api_key,
        request_json=counted_request,
    )
    started = time.monotonic()
    result = LivepeerStoryboardContentGenerationV1(
        endpoint_adapter=adapter
    ).run(
        recipe,
        execution_approved=True,
        wait_for_completion=True,
        timeout_seconds=args.timeout_seconds,
        poll_interval_seconds=args.poll_interval_seconds,
    )
    elapsed = time.monotonic() - started
    sys.stdout.write(
        json.dumps(
            {
                "result": result,
                "request_count": request_count,
                "elapsed_seconds": elapsed,
                "module_path": str(
                    Path(
                        sys.modules[
                            "roboflow_livepeer_blocks.storyboard"
                        ].__file__
                    ).resolve()
                ),
            },
            sort_keys=True,
        )
        + "\n"
    )
    return 0


def _execute_installed_wheel(
    wheel: Path,
    base_url: str,
    api_key_env: str,
    timeout_seconds: int,
    poll_interval_seconds: int,
    recipe: Mapping[str, Any],
) -> Mapping[str, Any]:
    with tempfile.TemporaryDirectory(prefix="phase5-storyboard-wheel-") as raw:
        root = Path(raw)
        target = root / "site"
        installed = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--no-deps",
                "--target",
                str(target),
                str(wheel),
            ],
            cwd=root,
            text=True,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if installed.returncode != 0:
            raise EvidenceError(
                f"wheel installation failed: {installed.stderr[-500:]}"
            )
        recipe_path = root / "recipe.json"
        recipe_path.write_text(
            json.dumps(recipe, sort_keys=True),
            encoding="utf-8",
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(target)
        completed = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--internal-run",
                "--recipe",
                str(recipe_path),
                "--base-url",
                base_url,
                "--api-key-env",
                api_key_env,
                "--timeout-seconds",
                str(timeout_seconds),
                "--poll-interval-seconds",
                str(poll_interval_seconds),
            ],
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout_seconds + 35,
            check=False,
        )
        if completed.returncode != 0:
            raise EvidenceError(
                f"installed Storyboard execution failed: {completed.stderr[-500:]}"
            )
        try:
            payload = json.loads(completed.stdout)
        except json.JSONDecodeError as exc:
            raise EvidenceError("installed Storyboard runner returned invalid JSON") from exc
        module_path = Path(str(payload.get("module_path") or "")).resolve()
        if target.resolve() not in module_path.parents:
            raise EvidenceError("Storyboard module was not loaded from installed wheel")
        return payload


def build_evidence(
    *,
    wheel: Path,
    recipe: Mapping[str, Any],
    base_url: str,
    expected_base_url: str,
    api_key_env: str,
    execution_approval_reference: str,
    spend_limit_usd: float,
    account_spend_cap_confirmed: bool,
    account_spend_cap_reference: str,
    cost_confirmation_reference: str | None = None,
    post_execution_account_reference: str | None = None,
    timeout_seconds: int = 300,
    poll_interval_seconds: int = 10,
    allow_local: bool = False,
    runner: InstalledRunner | None = None,
) -> dict[str, Any]:
    """Execute one bounded approved recipe and return secret-free evidence."""

    target = _validate_target(
        base_url,
        expected_base_url,
        allow_local=allow_local,
    )
    approval = _assert_reference(
        execution_approval_reference,
        label="execution approval",
    )
    if not wheel.is_file() or wheel.suffix != ".whl":
        raise EvidenceError("an existing built wheel is required")
    if not 0 < spend_limit_usd:
        raise EvidenceError("spend_limit_usd must be positive")
    if account_spend_cap_confirmed is not True:
        raise EvidenceError("an externally configured account spend cap is required")
    spend_cap_reference = _assert_reference(
        account_spend_cap_reference,
        label="account spend cap",
    )
    if not 1 <= timeout_seconds <= 600:
        raise EvidenceError("timeout_seconds must be in [1, 600]")
    if not 1 <= poll_interval_seconds <= 60:
        raise EvidenceError("poll_interval_seconds must be in [1, 60]")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", api_key_env):
        raise EvidenceError("api_key_env must be an environment-variable name")
    api_key = os.environ.get(api_key_env, "").strip()
    if not api_key:
        raise EvidenceError(f"missing Storyboard credential env {api_key_env}")

    if runner is None:
        payload = _execute_installed_wheel(
            wheel,
            target,
            api_key_env,
            timeout_seconds,
            poll_interval_seconds,
            recipe,
        )
    else:
        payload = runner(
            wheel,
            target,
            api_key_env,
            timeout_seconds,
            poll_interval_seconds,
            recipe,
        )
    result = payload.get("result")
    if not isinstance(result, Mapping):
        raise EvidenceError("Storyboard runner omitted the block result")
    request_count = payload.get("request_count")
    elapsed = payload.get("elapsed_seconds")
    status = str(result.get("status") or "")
    if (
        status not in _SUCCESSFUL_HANDOFFS
        or not str(result.get("job_id") or "")
        or result.get("external_execution") is not True
        or result.get("publish_performed") is not False
        or not isinstance(request_count, int)
        or request_count < 1
        or not isinstance(elapsed, (int, float))
        or elapsed < 0
        or elapsed > timeout_seconds
    ):
        raise EvidenceError("Storyboard block did not return a bounded safe handoff")
    if (
        status == "awaiting_confirmation"
        and result.get("approval_required") is not True
    ):
        raise EvidenceError("Storyboard cost confirmation boundary was lost")
    cost_confirmation = str(cost_confirmation_reference or "").strip()
    if status != "awaiting_confirmation":
        cost_confirmation = _assert_reference(
            cost_confirmation,
            label="prior human cost confirmation",
        )
    account_observation = str(post_execution_account_reference or "").strip()
    if status != "awaiting_confirmation":
        account_observation = _assert_reference(
            account_observation,
            label="post-execution account observation",
        )
    recipe_hash = str(result.get("recipe_sha256") or "")
    if re.fullmatch(r"[0-9a-f]{64}", recipe_hash) is None:
        raise EvidenceError("Storyboard block omitted its recipe hash")
    job = result.get("job")
    if not isinstance(job, Mapping):
        raise EvidenceError("Storyboard block omitted its job envelope")
    observed_cost_usd = _observed_cost_usd(job)
    if observed_cost_usd is None:
        raise EvidenceError("Storyboard job omitted bounded cost evidence")
    if observed_cost_usd < 0 or observed_cost_usd > spend_limit_usd:
        raise EvidenceError("Storyboard observed cost exceeds the approved spend limit")

    evidence = {
        "schema_version": SCHEMA_VERSION,
        "status": "passed",
        "observed_at": _utc_now(),
        "base_url": target,
        "execution_surface": "installed_wheel",
        "package_wheel_sha256": _sha256(wheel.read_bytes()),
        "execution_approved": True,
        "execution_approval_reference": approval,
        "external_execution": True,
        "bounded": True,
        "timeout_seconds": timeout_seconds,
        "elapsed_seconds": elapsed,
        "request_count": request_count,
        "recipe_sha256": recipe_hash,
        "job_id": str(result["job_id"]),
        "job_status": status,
        "account_spend_cap_configured": True,
        "account_spend_cap_reference": spend_cap_reference,
        "approved_spend_limit_usd": spend_limit_usd,
        "observed_cost_usd": observed_cost_usd,
        "observed_cost_within_approved_limit": True,
        "cost_gate_auto_confirmed": False,
        "prior_human_cost_confirmation_reference": cost_confirmation,
        "post_execution_account_reference": account_observation,
        "publish_performed": False,
        "secret_free": True,
    }
    _assert_secret_free(evidence, secrets=(api_key,))
    return evidence


def _write_json_atomic(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        delete=False,
    ) as handle:
        temporary = Path(handle.name)
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(temporary, path)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--internal-run", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--wheel", type=Path)
    parser.add_argument("--recipe", type=Path, required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--expected-base-url")
    parser.add_argument("--api-key-env", default="STORYBOARD_API_KEY")
    parser.add_argument("--execution-approved", action="store_true")
    parser.add_argument("--execution-approval-reference")
    parser.add_argument("--approved-spend-limit-usd", type=float)
    parser.add_argument("--account-spend-cap-confirmed", action="store_true")
    parser.add_argument("--account-spend-cap-reference")
    parser.add_argument("--cost-confirmation-reference")
    parser.add_argument("--post-execution-account-reference")
    parser.add_argument("--timeout-seconds", type=int, default=300)
    parser.add_argument("--poll-interval-seconds", type=int, default=10)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.internal_run:
        try:
            return _internal_run(args)
        except (EvidenceError, OSError, ValueError) as exc:
            sys.stderr.write(f"Storyboard installed runner failed: {exc}\n")
            return 1
    try:
        if not args.execution_approved:
            raise EvidenceError("--execution-approved is required")
        if args.wheel is None:
            raise EvidenceError("--wheel is required")
        if not args.expected_base_url:
            raise EvidenceError("--expected-base-url is required")
        if not args.execution_approval_reference:
            raise EvidenceError("--execution-approval-reference is required")
        if args.approved_spend_limit_usd is None:
            raise EvidenceError("--approved-spend-limit-usd is required")
        if not args.account_spend_cap_reference:
            raise EvidenceError("--account-spend-cap-reference is required")
        recipe = json.loads(args.recipe.read_text(encoding="utf-8"))
        if not isinstance(recipe, Mapping):
            raise EvidenceError("recipe must be a JSON object")
        evidence = build_evidence(
            wheel=args.wheel.resolve(),
            recipe=recipe,
            base_url=args.base_url,
            expected_base_url=args.expected_base_url,
            api_key_env=args.api_key_env,
            execution_approval_reference=args.execution_approval_reference,
            spend_limit_usd=args.approved_spend_limit_usd,
            account_spend_cap_confirmed=args.account_spend_cap_confirmed,
            account_spend_cap_reference=args.account_spend_cap_reference,
            cost_confirmation_reference=args.cost_confirmation_reference,
            post_execution_account_reference=(
                args.post_execution_account_reference
            ),
            timeout_seconds=args.timeout_seconds,
            poll_interval_seconds=args.poll_interval_seconds,
        )
        _write_json_atomic(args.output.resolve(), evidence)
    except (
        EvidenceError,
        json.JSONDecodeError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        sys.stderr.write(f"Phase 5 Storyboard evidence failed: {exc}\n")
        return 1
    sys.stdout.write(
        json.dumps(
            {
                "ok": True,
                "output": str(args.output.resolve()),
                "job_id": evidence["job_id"],
                "job_status": evidence["job_status"],
            },
            sort_keys=True,
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
