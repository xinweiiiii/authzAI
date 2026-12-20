"""examples/mcp-server runs as published, offline, and refuses what it says it refuses.

And its server side really is the tool owner's code alone: ``server.py`` imports
``agentic_auth.verify`` and nothing else from Agentic Auth, which is what lets a tool owner
install the verifier without the control plane.
"""

from __future__ import annotations

import ast
import importlib.util
import socket
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "mcp-server"


def test_the_server_side_imports_only_the_verifier() -> None:
    tree = ast.parse((EXAMPLE / "server.py").read_text())
    modules = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    ours = {m for m in modules if m.split(".")[0] == "agentic_auth"}
    assert ours == {"agentic_auth.verify"}


async def test_the_example_runs_offline_and_admits_only_the_bound_call(monkeypatch) -> None:
    def refuse(*_a, **_k):
        raise AssertionError("the example opened a network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.syspath_prepend(str(EXAMPLE))
    spec = importlib.util.spec_from_file_location("mcp_server_run_local", EXAMPLE / "run_local.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    lines: list[str] = []
    outcomes = await module.main(log=lines.append)

    assert outcomes == {
        "read_balance, no grant": "refused",
        "read_balance, its grant": "ran",
        "read_balance, stolen grant": "refused",
        "terminate_account, read_balance's grant": "refused",
        "terminate_account, other arguments": "refused",
        "terminate_account, bound arguments": "ran",
        "terminate_account, same token again": "refused",
    }
    reasons = [line.rsplit("not admitted: ", 1)[1] for line in lines if "not admitted: " in line]
    assert reasons == [
        "GRANT_MISSING",
        "IDENTITY_MISSING",
        "GRANT_TARGET_MISMATCH",
        "TXN_PARAMS_MISMATCH",
        "TXN_REPLAY",
    ]
