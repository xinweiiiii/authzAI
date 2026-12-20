"""An MCP server that admits a tool call only with an Agentic Auth grant.

This is the tool owner's side, and all of it: one middleware on an ordinary ``MCPServer``.
It imports ``agentic_auth.verify`` (installable with ``pyjwt[crypto]`` alone) and the MCP
SDK, nothing from the control plane, and it verifies offline once bootstrapped.

Every ``tools/call`` is checked before the tool runs:

- the grant (``Authorization``) is signed by the control plane, and its audience is this
  exact tool;
- the identity (``Agent-Identity``) is signed by the enrolled agent holding the grant;
- for a privileged tool, the transaction token (``Txn-Token``) is bound to these exact
  arguments and has not been used before.

A refused call never reaches the tool. It comes back as a tool error naming the check
that failed, so the agent, or the model driving it, can see why. A tool this server has not
mapped to a target is refused too: forgetting to protect a tool fails closed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from mcp.server import ServerRequestContext
from mcp.server.context import CallNext, HandlerResult
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from agentic_auth.verify import Verifier


@dataclass(frozen=True)
class Protected:
    """What a tool is called in grants, and whether it needs a transaction token."""

    target: str
    privileged: bool = False


class AdmitToolCalls:
    """MCP server middleware: ``Verifier.admit()`` in front of every tool call."""

    def __init__(self, verifier: Verifier, tools: dict[str, Protected]) -> None:
        self._verifier = verifier
        self._tools = tools

    async def __call__(
        self, ctx: ServerRequestContext[Any, Any], call_next: CallNext
    ) -> HandlerResult:
        if ctx.method != "tools/call":
            return await call_next(ctx)
        params = ctx.params or {}
        name = params.get("name")
        protected = self._tools.get(name) if isinstance(name, str) else None
        if protected is None:
            return refusal("TOOL_NOT_PROTECTED", f"no target is configured for tool {name!r}")

        headers = getattr(ctx.request, "headers", None) or {}
        arguments = params.get("arguments") or {}
        admission = self._verifier.admit(
            headers,
            target=protected.target,
            params=arguments if protected.privileged else None,
            privileged=protected.privileged,
        )
        if not admission.ok:
            return refusal(admission.reason or "NOT_ADMITTED", admission.detail or "")
        return await call_next(ctx)


def refusal(reason: str, detail: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=f"not admitted: {reason}")],
        structured_content={"error": {"code": "not_admitted", "reason": reason, "detail": detail}},
        is_error=True,
    )


def build_server(verifier: Verifier) -> MCPServer:
    server = MCPServer(
        "accounts",
        # Leave logging to the application that hosts this server.
        log_level=None,
        middleware=[
            AdmitToolCalls(
                verifier,
                {
                    "read_balance": Protected("mcp://accounts.internal/read_balance"),
                    "terminate_account": Protected(
                        "mcp://accounts.internal/terminate_account", privileged=True
                    ),
                },
            )
        ],
    )

    @server.tool()
    def read_balance(account_id: str) -> str:
        """The account's current balance."""
        return f"{account_id}: 1,204.50 SGD"

    @server.tool()
    def terminate_account(account_id: str, reason: str) -> str:
        """Close the account. Irreversible."""
        return f"{account_id}: terminated ({reason})"

    return server
