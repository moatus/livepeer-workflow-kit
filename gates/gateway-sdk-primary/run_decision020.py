#!/usr/bin/env python3
"""Current offline Decision-020 gate; no live or paid execution."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    environment = {
        **os.environ,
        "PIP_NO_INDEX": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    }
    tests = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_gateway_sdk_decision020.py",
            "tests/test_json_failure_boundary.py",
            "tests/test_gateway_sdk_m3.py",
            "tests/test_gateway_sdk_m4.py",
            "tests/test_entrypoint_dotenv.py",
        ],
        cwd=ROOT,
        env=environment,
        check=False,
    )
    if tests.returncode:
        return tests.returncode
    clean = subprocess.run(
        [sys.executable, "gates/gateway-sdk-primary/run_final_exception.py", "--json"],
        cwd=ROOT,
        env=environment,
        check=False,
    )
    return clean.returncode


if __name__ == "__main__":
    raise SystemExit(main())
