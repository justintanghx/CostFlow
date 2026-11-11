"""Pure checks for explicit reuse of an empty, owned fixture network."""

import ast
import copy
import json
from pathlib import Path

import pytest

SOURCE = Path(__file__).parent / "release_controller_fixture" / "prepare_local_fixture.py"
FUNCTION = next(
    node
    for node in ast.parse(SOURCE.read_text(encoding="utf-8")).body
    if isinstance(node, ast.FunctionDef) and node.name == "existing_fixture_network"
)
NAME = "costflow-2426-rehearsal-success-20261110_default"
NETWORK = {
    "Name": NAME,
    "Driver": "bridge",
    "Scope": "local",
    "Containers": {},
    "Labels": {"com.docker.compose.project": NAME.removesuffix("_default")},
}


def call(value, name=NAME):
    def require(ok, message):
        if not ok:
            raise RuntimeError(message)

    def run(argv):
        assert argv == ["docker", "network", "inspect", name]
        return json.dumps([value])

    scope = {"json": json, "run": run, "require": require}
    exec(compile(ast.Module(body=[FUNCTION], type_ignores=[]), str(SOURCE), "exec"), scope)
    return scope["existing_fixture_network"](name)


def test_empty_owned_network_is_explicit_external_reference():
    assert call(NETWORK) == {"default": {"external": True, "name": NAME}}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("Containers", {"other": {}}),
        ("Containers", None),
        ("Driver", "overlay"),
        ("Scope", "swarm"),
        ("Name", "another"),
        ("Labels", {}),
        ("Labels", {"com.docker.compose.project": "other"}),
    ],
)
def test_active_unowned_or_wrong_network_refused(key, value):
    changed = copy.deepcopy(NETWORK)
    changed[key] = value
    with pytest.raises(RuntimeError):
        call(changed)


def test_nonfixture_name_refused_before_inspection():
    with pytest.raises(RuntimeError, match="Not a fixture"):
        call(NETWORK, "bridge")


def test_postgres_readiness_uses_tcp_not_temporary_init_socket():
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    commands = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.List)
        and any(isinstance(x, ast.Constant) and x.value == "pg_isready" for x in node.elts)
    ]
    assert len(commands) == 1
    values = [x.value if isinstance(x, ast.Constant) else None for x in commands[0].elts]
    assert values[values.index("-h") + 1] == "127.0.0.1"
