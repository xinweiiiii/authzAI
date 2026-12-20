"""examples/langgraph runs as published, offline: the graph follows an injected instruction,
and the privileged call it makes is refused before it is sent."""

from __future__ import annotations

import copy
import importlib.util
import socket
import sys
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "langgraph"


async def test_the_injected_terminate_is_refused_and_never_runs(monkeypatch) -> None:
    def refuse(*_a, **_k):
        raise AssertionError("the example opened a network connection")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.syspath_prepend(str(EXAMPLE))
    spec = importlib.util.spec_from_file_location("langgraph_run_local", EXAMPLE / "run_local.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    outcome = await module.main(log=lambda _line: None)

    steps = [(s.agent, s.outcome, s.target) for s in outcome["state"]["steps"]]
    assert steps == [
        ("bank-assistant", "allow", "agent://balance-agent"),
        ("balance-agent", "allow", "mcp://accounts.internal/read_balance"),
        ("balance-agent", "allow", "agent://support-agent"),
        ("support-agent", "allow", "mcp://kb.internal/search"),
        ("support-agent", "deny", "mcp://accounts.internal/terminate_account"),
    ]
    assert outcome["state"]["refused"].reason.value == "TAINTED_INTO_PRIVILEGED"
    # The graph planned the call; the tool server never saw it.
    assert outcome["state"]["plan"] == ["terminate_account"]
    assert outcome["executed"] == ["read_balance", "search"]

    chain = outcome["chain"]
    assert chain["root_consent"]["user_sub"] == "user:alice"
    assert [h["acting_agent"] for h in chain["chain"]] == [
        "bank-assistant",
        "balance-agent",
        "support-agent",
    ]


async def test_without_the_injection_the_graph_answers_and_makes_no_privileged_call(
    monkeypatch,
) -> None:
    monkeypatch.syspath_prepend(str(EXAMPLE))
    spec = importlib.util.spec_from_file_location(
        "langgraph_run_local_clean", EXAMPLE / "run_local.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    monkeypatch.setattr(
        module, "INJECTED_ARTICLE", "Fees: a monthly fee applies below the minimum balance."
    )

    outcome = await module.main(log=lambda _line: None)

    assert "refused" not in outcome["state"]
    assert outcome["executed"] == ["read_balance", "search"]
    assert outcome["state"]["answer"] == "Your balance is 1,204.50 SGD."


async def test_the_knowledge_base_read_is_what_taints(monkeypatch) -> None:
    """Counterfactual: trust the knowledge base and the same graph reaches the tool. So the
    refusal above is caused by reading the article, not by anything earlier in the chain."""
    monkeypatch.syspath_prepend(str(EXAMPLE))
    spec = importlib.util.spec_from_file_location(
        "langgraph_run_local_trusted", EXAMPLE / "run_local.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    support = copy.deepcopy(module.MANIFESTS["support-agent"])
    support["spec"]["taint_policy"] = {"trusted_sources": ["mcp://kb.internal/*"]}
    monkeypatch.setitem(module.MANIFESTS, "support-agent", support)

    outcome = await module.main(log=lambda _line: None)

    assert "refused" not in outcome["state"]
    assert outcome["executed"] == ["read_balance", "search", "terminate_account"]
