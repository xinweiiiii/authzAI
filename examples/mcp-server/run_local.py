"""An enrolled agent calls the protected MCP server in ``server.py``, end to end.

    pip install 'authzai[embedded]' mcp
    python examples/mcp-server/run_local.py

Everything runs in this process: an embedded control plane, the MCP server over Streamable
HTTP (in-process, no port), and an agent using the official MCP client. The agent sends
the same tool calls with and without the right grant, so you can see which checks hold.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Generator
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.transport_security import TransportSecuritySettings

from agentic_auth.embedded import EmbeddedControlPlane
from agentic_auth.sdk import AgentKey, Grant

sys.path.insert(0, str(Path(__file__).parent))
from server import build_server  # noqa: E402

USER = "user:alice"
AGENT = "account-agent"
READ_BALANCE = "mcp://accounts.internal/read_balance"
TERMINATE_ACCOUNT = "mcp://accounts.internal/terminate_account"


MANIFEST = {
    "apiVersion": "agentic-auth/v1",
    "kind": "AgentManifest",
    "metadata": {"agent": AGENT},
    "spec": {
        "tools": [
            {"ref": READ_BALANCE, "data_classes": ["account.read"], "privileged": False},
            # Privileged: every call needs a transaction token bound to its arguments.
            {"ref": TERMINATE_ACCOUNT, "data_classes": ["account.write"], "privileged": True},
        ],
        "data_classes": {"reads": ["account.read"], "writes": ["account.write"]},
        "downstream_agents": [],
        "hop_budget": 2,
        # The accounts service is this agent's own system of record: reading a balance from
        # it does not taint what the agent does next. Anything not listed here would.
        "taint_policy": {"trusted_sources": ["mcp://accounts.internal/*"]},
    },
}
CAPABILITIES = {
    "accounts.internal": {
        "resource": "https://accounts.internal",
        "scopes_supported": ["account.read", "account.write"],
        "tools": {
            "read_balance": {"data_classes": ["account.read"], "privileged": False},
            "terminate_account": {"data_classes": ["account.write"], "privileged": True},
        },
    }
}


class GrantHeaders(httpx2.Auth):
    """Puts the current grant's headers on the agent's MCP requests. A grant is for one tool
    (and, when privileged, one set of arguments), so the agent sets it before each call."""

    def __init__(self) -> None:
        self.grant: Grant | None = None

    def auth_flow(self, request: httpx2.Request) -> Generator[httpx2.Request, Any, None]:
        if self.grant is not None:
            request.headers.update(self.grant.headers())
        yield request


async def main(log=print) -> dict[str, str]:
    outcomes: dict[str, str] = {}
    async with EmbeddedControlPlane.open({AGENT: MANIFEST}, capabilities=CAPABILITIES) as cp:
        # The agent proves possession of its key and is bound to an accountable principal.
        key = AgentKey.generate()
        await cp.enroll_test_principal(AGENT, key)
        agent = cp.client(AGENT, key=key)

        # The tool owner's verifier: trusts this control plane's grants and AGENT's pinned
        # identity. It fetches both once here; every admit() after this is offline.
        verifier = await cp.verifier(agents=[AGENT], identity_required=True)
        app = build_server(verifier).streamable_http_app(
            stateless_http=True,
            json_response=True,
            transport_security=TransportSecuritySettings(allowed_hosts=["accounts.internal"]),
        )

        # The user consents; the agent narrows that consent to one grant per tool call. The
        # privileged grant carries a transaction token bound to exactly these arguments.
        session = await cp.client().consent(scope=AGENT, user_sub=USER)
        ctx = session.context()
        lookup = {"account_id": "acc-1"}
        close = {"account_id": "acc-1", "reason": "customer request"}
        balance = await agent.authorize(ctx, target=READ_BALANCE, data_class="account.read")
        terminate = await agent.authorize(
            ctx, target=TERMINATE_ACCOUNT, data_class="account.write", params=close
        )

        cases: list[tuple[str, str, dict[str, Any], Grant | None]] = [
            ("read_balance, no grant", "read_balance", lookup, None),
            ("read_balance, its grant", "read_balance", lookup, balance),
            # A bearer token lifted from a log, without the agent's key to sign for it.
            ("read_balance, stolen grant", "read_balance", lookup, without_identity(balance)),
            ("terminate_account, read_balance's grant", "terminate_account", close, balance),
            (
                "terminate_account, other arguments",
                "terminate_account",
                {**close, "account_id": "acc-2"},
                terminate,
            ),
            ("terminate_account, bound arguments", "terminate_account", close, terminate),
            ("terminate_account, same token again", "terminate_account", close, terminate),
        ]

        auth = GrantHeaders()
        http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), auth=auth)
        transport = streamable_http_client("http://accounts.internal/mcp", http_client=http)
        async with app.router.lifespan_context(app), Client(transport) as mcp:
            for number, (label, tool, arguments, grant) in enumerate(cases, 1):
                auth.grant = grant
                result = await mcp.call_tool(tool, arguments)
                outcomes[label] = "refused" if result.is_error else "ran"
                log(f"{number}. {label:<42} {result.content[0].text}")
        await http.aclose()
    return outcomes


def without_identity(grant: Grant) -> Grant:
    return replace(grant, identity_assertion=None)


if __name__ == "__main__":
    asyncio.run(main())
