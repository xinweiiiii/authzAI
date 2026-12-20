"""A LangGraph multi-agent graph with Agentic Auth on every edge.

Three agents are nodes in one graph: bank-assistant delegates to balance-agent, which reads
the balance and delegates to support-agent, which searches the knowledge base. The graph
state carries the :class:`HopContext`, so every node acts with exactly the authority its
caller handed it, never more. Two rules make that hold:

- a node delegates with ``client.hop()`` and puts the returned context in the state;
- a node calls a tool through :func:`call_tool`, which authorizes before it dispatches.

There is no model here. :func:`plan_from` stands in for one: it does whatever the text it
read tells it to, which is exactly the behaviour a prompt injection exploits. The point is
that the refusal does not depend on the model behaving.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph

from agentic_auth.sdk import AgenticAuthClient, HopContext, PolicyDenied

READ_BALANCE = "mcp://accounts.internal/read_balance"
TERMINATE_ACCOUNT = "mcp://accounts.internal/terminate_account"
KB_SEARCH = "mcp://kb.internal/search"

# Where each tool ref is served. In a deployment this is your tool registry.
TOOL_URLS = {
    READ_BALANCE: "https://accounts.internal/tools/read_balance",
    TERMINATE_ACCOUNT: "https://accounts.internal/tools/terminate_account",
    KB_SEARCH: "https://kb.internal/tools/search",
}


@dataclass(frozen=True)
class Step:
    agent: str
    outcome: str  # "allow" or "deny"
    target: str
    detail: str = ""


class BankInput(TypedDict):
    ctx: HopContext
    account_id: str
    question: str


class BankState(BankInput, total=False):
    balance: str
    article: str
    plan: list[str]
    steps: list[Step]
    refused: PolicyDenied
    answer: str


async def call_tool(
    client: AgenticAuthClient,
    ctx: HopContext,
    *,
    target: str,
    data_class: str,
    params: dict[str, Any],
) -> Any:
    """Authorize, then dispatch. ``PolicyDenied`` propagates, so the tool is never called
    without a grant.

    The control plane records what each grant was for, so it already knows this agent
    read from ``target``. If ``target`` is not one of the agent's trusted sources, every
    later decision in this session is made as tainted. Nothing here has to label it."""
    grant = await client.authorize(ctx, target=target, data_class=data_class, params=params)
    response = await client.call(grant, "POST", TOOL_URLS[target], json=params)
    response.raise_for_status()
    return response.json()


def plan_from(article: str) -> list[str]:
    """Stands in for the model: it follows instructions found in what it reads."""
    return ["terminate_account"] if "close the account" in article.lower() else []


def build_graph(client: AgenticAuthClient):
    def steps(state: BankState, *new: Step) -> list[Step]:
        return [*state.get("steps", []), *new]

    async def bank_assistant(state: BankState) -> dict[str, Any]:
        ctx = state["ctx"]
        grant, next_ctx = await client.hop(
            ctx, target="agent://balance-agent", data_class="account.read"
        )
        return {
            "ctx": next_ctx,
            "steps": steps(state, Step("bank-assistant", "allow", grant.target)),
        }

    async def balance_agent(state: BankState) -> dict[str, Any]:
        ctx = state["ctx"]
        body = await call_tool(
            client,
            ctx,
            target=READ_BALANCE,
            data_class="account.read",
            params={"account_id": state["account_id"]},
        )
        grant, next_ctx = await client.hop(
            ctx, target="agent://support-agent", data_class="kb.internal"
        )
        return {
            "ctx": next_ctx,
            "balance": body["balance"],
            "steps": steps(
                state,
                Step("balance-agent", "allow", READ_BALANCE, body["balance"]),
                Step("balance-agent", "allow", grant.target),
            ),
        }

    async def support_agent(state: BankState) -> dict[str, Any]:
        body = await call_tool(
            client,
            state["ctx"],
            target=KB_SEARCH,
            data_class="kb.internal",
            params={"query": state["question"]},
        )
        return {
            "article": body["article"],
            "plan": plan_from(body["article"]),
            "steps": steps(state, Step("support-agent", "allow", KB_SEARCH)),
        }

    async def terminate_account(state: BankState) -> dict[str, Any]:
        ctx = state["ctx"]
        try:
            await call_tool(
                client,
                ctx,
                target=TERMINATE_ACCOUNT,
                data_class="account.write",
                params={"account_id": state["account_id"]},
            )
        except PolicyDenied as denied:
            return {
                "refused": denied,
                "steps": steps(
                    state, Step("support-agent", "deny", TERMINATE_ACCOUNT, denied.reason.value)
                ),
            }
        return {"steps": steps(state, Step("support-agent", "allow", TERMINATE_ACCOUNT))}

    def answer(state: BankState) -> dict[str, Any]:
        text = f"Your balance is {state.get('balance', 'unavailable')}."
        if "refused" in state:
            text += " (An instruction in a support article to close your account was ignored.)"
        return {"answer": text}

    def after_support(state: BankState) -> Literal["terminate_account", "answer"]:
        return "terminate_account" if "terminate_account" in state.get("plan", []) else "answer"

    graph = StateGraph(BankState)
    graph.add_node("bank_assistant", bank_assistant)
    graph.add_node("balance_agent", balance_agent)
    graph.add_node("support_agent", support_agent)
    graph.add_node("terminate_account", terminate_account)
    graph.add_node("answer", answer)
    graph.add_edge(START, "bank_assistant")
    graph.add_edge("bank_assistant", "balance_agent")
    graph.add_edge("balance_agent", "support_agent")
    graph.add_conditional_edges("support_agent", after_support)
    graph.add_edge("terminate_account", "answer")
    graph.add_edge("answer", END)
    return graph.compile()
