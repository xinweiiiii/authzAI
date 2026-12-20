# Protect your own MCP server

```bash
pip install 'authzai[examples]'
python examples/mcp-server/run_local.py
```

If you own an MCP server, you do not need the agents that call it to cooperate. You can
require that every tool call carries an Agentic Auth grant, and refuse the call before the
tool runs. `server.py` shows how: one middleware on an ordinary `MCPServer` from the
official MCP Python SDK.

`run_local.py` enrolls an agent and has it call the server through the official MCP client
seven times, with and without the right credentials:

```text
1. read_balance, no grant                     not admitted: GRANT_MISSING
2. read_balance, its grant                    acc-1: 1,204.50 SGD
3. read_balance, stolen grant                 not admitted: IDENTITY_MISSING
4. terminate_account, read_balance's grant    not admitted: GRANT_TARGET_MISMATCH
5. terminate_account, other arguments         not admitted: TXN_PARAMS_MISMATCH
6. terminate_account, bound arguments         acc-1: terminated (customer request)
7. terminate_account, same token again        not admitted: TXN_REPLAY
```

| # | What it shows |
|---|---|
| 1 | A call without a grant is refused. |
| 3 | A grant alone is not enough. Without the enrolled agent's signature over it (`Agent-Identity`), a bearer token lifted from a log is refused. |
| 4 | A grant is for one tool. The grant for `read_balance` does not open `terminate_account`. |
| 5 | A privileged call needs a transaction token bound to its exact arguments. Change `account_id` and it is refused. |
| 7 | A transaction token works once. |

## The server side

```python
server = MCPServer(
    "accounts",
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
```

`AdmitToolCalls` runs `Verifier.admit()` on every `tools/call`, using the HTTP headers and
the call's arguments. A refused call comes back as a tool error that names the failed
check, so the agent, or the model driving it, can see why. A tool missing from the mapping
is refused, so forgetting to protect a tool fails closed. Other MCP methods, such as
`tools/list`, pass through.

`server.py` imports `agentic_auth.verify` and nothing else from Agentic Auth. That module
installs with `pyjwt[crypto]` alone. After `bootstrap()` it verifies offline against the
control plane's published keys and the agents' pinned identities, with no call back to the
control plane per request. In a deployment, build the verifier with `HttpJwks`,
`HttpAnchors` and `RedisReplay` (see `docs/verifier-library.md`). The example takes it from
`cp.verifier()`.

## The agent side

The agent narrows the user's consent to one grant per tool call with
`client.authorize(...)`. A privileged call passes `params=` so the grant comes with a
transaction token bound to those arguments. `GrantHeaders`, a small `httpx2.Auth`, puts
the current grant's headers on the MCP client's requests.

## How this differs from `examples/mcp-oauth`

`mcp-oauth` puts the Agentic Auth connector proxy in front of a tool server you do not
modify, for an MCP client that knows nothing about Agentic Auth. This example is the
other boundary: you own the server, and it verifies grants itself.

**Embedded mode is for development and testing only.**
`tests/integration/test_examples_mcp_server.py` runs this example as published, offline.
