"""Gateway call block static no-app-branching contracts."""

from __future__ import annotations

import ast

import pytest

from tests.support.paths import repo_root

ROOT = repo_root(__file__)


def test_runtime_and_gateway_transports_have_no_app_id_branching() -> None:
    paths = (
        ROOT / "livepeer_roboflow" / "runtime.py",
        ROOT / "livepeer_roboflow" / "capabilities" / "gateway_sdk.py",
        ROOT / "livepeer_roboflow" / "capabilities" / "gateway_sdk_offline.py",
        ROOT / "livepeer_roboflow" / "capabilities" / "adapters.py",
    )
    for path in paths:
        violations = _app_id_branching_violations(
            path.read_text(encoding="utf-8"),
            filename=str(path),
        )
        assert not violations, "\n".join(violations)


@pytest.mark.parametrize(
    "source",
    [
        'def f(app):\n    if app == "livepeer-example/hello-world":\n        return 1\n',
        'def f(app):\n    if app == "rembg-bg-remove":\n        return 1\n',
        'def f(application):\n    return 1 if application == "demucs-stem-split" else 2\n',
        'def f(app):\n    if app in {"real-esrgan-upscale", "other"}:\n        return 1\n',
        'def f(app):\n    if app.startswith("rembg"):\n        return 1\n',
        (
            'HANDLERS = {"whisper-large-v3-asr": object()}\n'
            'def f(app):\n    return HANDLERS[app]\n'
        ),
        (
            'APPS = {"livepeer/parler-tts-mini"}\n'
            'def f(application):\n    if application in APPS:\n        return 1\n'
        ),
    ],
)
def test_app_id_branching_checker_flags_synthetic_patterns(source: str) -> None:
    assert _app_id_branching_violations(source, filename="<synthetic>")


def test_app_id_branching_checker_allows_neutral_driver_and_content_literals() -> None:
    source = '''
DRIVERS = {"gateway.call.single-shot-json@v1": object()}
def f(content_type, driver_id):
    if str(content_type).lower() != "application/json":
        return None
    return DRIVERS[driver_id]
'''
    assert not _app_id_branching_violations(source, filename="<neutral>")


SPEC_SINGLE_SHOT_APP_IDS = frozenset(
    {
        "livepeer-example/hello-world",
        "rembg-bg-remove",
        "whisper-large-v3-asr",
        "livepeer/parler-tts-mini",
        "demucs-stem-split",
        "real-esrgan-upscale",
    }
)


def _app_id_branching_violations(source: str, *, filename: str) -> list[str]:
    tree = ast.parse(source, filename=filename)
    app_table_names = _app_id_table_names(tree)
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.If, ast.IfExp)):
            reason = _app_condition_violation(node.test, app_table_names)
            if reason is not None:
                violations.append(
                    f"{filename} branches on advertised app id: "
                    f"{ast.get_source_segment(source, node.test) or ast.unparse(node.test)}"
                )
        elif isinstance(node, ast.Match) and _node_references_application_identifier(
            node.subject
        ):
            for case in node.cases:
                if _pattern_contains_app_literal(case.pattern):
                    violations.append(
                        f"{filename} matches on advertised app id: {ast.unparse(node.subject)}"
                    )
                    break
        elif isinstance(node, ast.Dict) and _dict_has_app_id_key(node):
            violations.append(
                f"{filename} defines an advertised-app keyed dispatch table"
            )
    return violations


def _app_condition_violation(
    node: ast.AST,
    app_table_names: frozenset[str],
) -> str | None:
    if not _node_references_application_identifier(node):
        return None
    if any(_is_app_literal(value) for value in _string_literals(node)):
        return "literal"
    if any(
        isinstance(item, ast.Name) and item.id in app_table_names
        for item in ast.walk(node)
    ):
        return "table"
    if _contains_app_prefix_check(node):
        return "prefix"
    return None


def _app_id_table_names(tree: ast.AST) -> frozenset[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        value = None
        targets: tuple[ast.expr, ...] = ()
        if isinstance(node, ast.Assign):
            value = node.value
            targets = tuple(node.targets)
        elif isinstance(node, ast.AnnAssign):
            value = node.value
            targets = (node.target,)
        if value is None or not _container_has_app_literal(value):
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                names.add(target.id)
    return frozenset(names)


def _container_has_app_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Dict):
        return _dict_has_app_id_key(node)
    if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
        return any(
            isinstance(item, ast.Constant)
            and isinstance(item.value, str)
            and _is_app_literal(item.value)
            for item in node.elts
        )
    return False


def _dict_has_app_id_key(node: ast.Dict) -> bool:
    return any(
        isinstance(key, ast.Constant)
        and isinstance(key.value, str)
        and _is_app_literal(key.value)
        for key in node.keys
    )


def _node_references_application_identifier(node: ast.AST) -> bool:
    return any(
        (
            isinstance(item, ast.Name)
            and _is_application_identifier(item.id)
        )
        or (
            isinstance(item, ast.Attribute)
            and _is_application_identifier(item.attr)
        )
        for item in ast.walk(node)
    )


def _is_application_identifier(identifier: str) -> bool:
    normalized = identifier.lower()
    return (
        normalized == "app"
        or normalized.endswith("_app")
        or normalized == "application"
        or normalized.endswith("_application")
        or normalized == "runner_app"
    )


def _string_literals(node: ast.AST) -> tuple[str, ...]:
    return tuple(
        item.value
        for item in ast.walk(node)
        if isinstance(item, ast.Constant) and isinstance(item.value, str)
    )


def _is_app_literal(value: str) -> bool:
    text = value.strip()
    return text in SPEC_SINGLE_SHOT_APP_IDS or (
        "/" in text and not text.startswith(("http://", "https://"))
    )


def _contains_app_prefix_check(node: ast.AST) -> bool:
    for item in ast.walk(node):
        if not isinstance(item, ast.Call):
            continue
        if not isinstance(item.func, ast.Attribute):
            continue
        if item.func.attr not in {"startswith", "endswith"}:
            continue
        if not _node_references_application_identifier(item.func.value):
            continue
        for argument in item.args:
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                if _is_known_app_prefix(argument.value):
                    return True
    return False


def _is_known_app_prefix(value: str) -> bool:
    text = value.strip()
    if len(text) < 3:
        return False
    return any(app_id.startswith(text) or app_id.endswith(text) for app_id in SPEC_SINGLE_SHOT_APP_IDS)


def _pattern_contains_app_literal(node: ast.AST) -> bool:
    return any(
        isinstance(item, ast.MatchValue)
        and isinstance(item.value, ast.Constant)
        and isinstance(item.value.value, str)
        and _is_app_literal(item.value.value)
        for item in ast.walk(node)
    )
