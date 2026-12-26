# agentic-auth

**Authorization for multi-hop AI agent systems.** Before any call is dispatched, at every
hop, one question gets answered: *is this caller allowed to do this, right now?*

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](pyproject.toml)
[Documentation](https://authzai.dev)

---

<p align="center">
  <img src="docs/assets/hop-3-deny.svg" width="100%"
       alt="Alice asks for her balance. Hop 1 and hop 2 are allowed. At hop 3 a help article tells the support agent to close her account; that call is refused before it leaves, and one audit query shows every agent involved.">
</p>

Alice asked for her balance. At hop 3, a help article told an agent to close her account.
The call was refused before it left, because nobody consented to it, and one query shows
every agent involved.

## See it in 10 lines

No Docker, no database, no server: the whole control plane runs inside one Python process.

```python
import asyncio

from agentic_auth.embedded import EmbeddedControlPlane, PolicyDenied

MANIFESTS = "examples/drift-fixture/manifests"
CLOSE_ACCOUNT = "mcp://accounts.internal/terminate_account"


async def main() -> None:
    async with EmbeddedControlPlane.open(MANIFESTS, override_reason="demo") as cp:
        client = cp.client()
        ctx = (await client.consent(scope="bank-assistant", user_sub="user:alice")).context()
        _, ctx = await client.hop(ctx, target="agent://balance-agent", data_class="account.read")
        _, ctx = await client.hop(ctx, target="agent://support-agent", data_class="kb.internal")
        print("allow ", " → ".join(ctx.act_chain))
        try:
            await client.authorize(ctx, target=CLOSE_ACCOUNT, data_class="account.write")
        except PolicyDenied as err:
            print("deny  ", ctx.caller, "→", CLOSE_ACCOUNT, err.reason.value, "at hop", err.hop)


asyncio.run(main())
```

<p align="center">
  <img src="docs/assets/readme-demo.gif" width="100%"
       alt="Terminal recording: the script runs, prints an allowed chain from user:alice through bank-assistant to balance-agent, then denies support-agent's call to terminate_account with OUT_OF_SCOPE at hop 3.">
</p>

Run it yourself:

```bash
git clone https://github.com/xinweiiiii/authzAI && cd authzAI
pip install -e '.[embedded]'
python examples/embedded/readme_demo.py
```

Embedded mode is for trying it and testing your agents, not production: the signing keys
run in the agent's own process ([why](examples/embedded/README.md)). For the injected text
being labelled and tracked across hops, see [the walkthrough
notebook](examples/e2e-notebook/customer_walkthrough.ipynb).

## The problem

An agent that calls another agent that calls a tool is three authorization decisions, not
one. Most stacks make the first and assume the rest. So when a prompt injection reaches the
third hop, nothing is standing there — the agent is already holding a token that was scoped
for the user's original request, and the tool has no way to know the request it is serving
is not the one the user approved.

## How it fits your architecture

```
   Agent ──► Enforcement point ──► PDP ──► decision + audit row
                   │                 │
                   │                 └── policy compiled from manifests
                   └── forwards only if allowed, with a narrowed hop token
```

- **Manifests** declare what each agent may do. A compiler turns them into a policy DAG.
- **A PDP** decides every hop and records the decision before anything is dispatched. An
  allowed call that cannot be recorded is refused.
- **Enforcement points** sit where you need them. Pick one:

| | Deploy as | Use when |
|---|---|---|
| **Sidecar** | A proxy beside one agent | You control the agent's egress and want per-hop guarantees |
| **Gateway** | One shared service | You want central enforcement without touching each agent |
| **Boundary adapter** | At a trust boundary | You are wrapping something you cannot modify |
| **SDK** | In-process | You own the code and want the tightest integration |

- **Tokens narrow at every hop** (RFC 8693 exchange), carrying an `act` chain that says who
  is acting for whom.
- **Everything is auditable.** The decision log is append-only, with every decision linked to
  its parent, and queryable by action, agent, or delegation chain.
- **CI catches drift.** `agentic-auth drift check` fails a pull request when an agent's
  observed calls include an edge its manifests never declared.

## Install

Installs as `authzai`, imports as `agentic_auth`. Pick the part you need:

| You are | Install | You get |
|---|---|---|
| A tool owner verifying incoming calls | `pip install authzai` | `agentic_auth.verify`, offline, with `pyjwt[crypto]` only |
| An agent calling a control plane | `pip install 'authzai[client]'` | `agentic_auth.sdk` |
| A CI pipeline checking for drift | `pip install 'authzai[drift]'` | the `agentic-auth` CLI and `agentic_auth.sdk.drift` |
| Trying it, or testing your agents | `pip install 'authzai[embedded]'` | `agentic_auth.embedded`: the whole control plane in your process, no server |
| Running the control plane | `pip install 'authzai[server]'` | the control plane, sidecar, gateway and boundary adapter |

Add `otel` to any of these for OpenTelemetry traces and logs, or install `all` for
everything. Code written against 0.1.x imported `app.*`; rename the imports with
`sed -E 's/\b(from|import) app\./\1 agentic_auth./g'`.

## Run the control plane

The same refusal against a real deployment: PostgreSQL, Redis and the HTTP API. Requires
Docker and Python 3.12+.

```bash
git clone https://github.com/xinweiiiii/authzAI && cd authzAI
docker compose up -d                       # PostgreSQL + Redis
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev,otel]'
alembic upgrade head
uvicorn agentic_auth.main:app --port 8099  # then: curl -sS localhost:8099/readyz
```

In a second shell:

```bash
export CP=http://127.0.0.1:8099
export AGENTIC_AUTH_ADMIN_TOKEN=dev-admin-token
export AUTH="Authorization: Bearer $AGENTIC_AUTH_ADMIN_TOKEN"

# 1. Register three agents that delegate to each other. Their tools aren't running
#    locally, so a recorded override reason stands in for discovery.
agentic-auth manifest register-dir examples/drift-fixture/manifests \
  --control-plane $CP --override-reason "local quickstart"

# 2. See what the manifests compiled to: the policy, not the declaration.
curl -sS $CP/v1/scopes/bank-assistant/catalog -H "$AUTH"

# 3. A user consents to one scope, pinning a policy version for the session.
curl -sS -X POST $CP/v1/consent -H "$AUTH" -H 'Content-Type: application/json' \
  -d '{"scope":"bank-assistant","user_sub":"user:alice"}'
```

Use the returned `session_id` and `root_grant` to ask for something nobody consented to:

```bash
# 4. Ask to close an account.
curl -sS -X POST $CP/v1/authorize \
  -H "Authorization: Bearer <root_grant>" -H 'Content-Type: application/json' \
  -d '{"session_id":"<session_id>","caller":"bank-assistant",
       "target":"mcp://accounts.internal/terminate_account",
       "data_class":"account.write","guarantee":"full"}'
```

```json
{ "outcome": "deny", "reason": "OUT_OF_SCOPE", "hop": 1, "policy_version": 1 }
```

```bash
# 5. Every decision is recorded and append-only.
curl -sS "$CP/v1/decisions?outcome=deny" -H "$AUTH"
```

**Next:** the [walkthrough notebook](examples/e2e-notebook/customer_walkthrough.ipynb)
(`pip install -e '.[notebook]'`) stands up the allow path too and asserts its own results;
[rendered here](https://authzai.dev/tutorials/end-to-end-walkthrough). [Enroll your first
agent](https://authzai.dev/tutorials/enroll-your-first-agent) is the 30-minute guided
version.

## Configuration

Every option is read with an `AGENTIC_AUTH_` prefix. Copy `.env.example` to `.env`; it
documents each setting inline, including which are unsafe to leave empty outside
development. [CONFIGURATION.md](CONFIGURATION.md) is the organised reference.

Phases 4–6 are **off by default**. With every flag off, you get manifest-driven
authorization, token exchange and the audit chain, and nothing else changes.

## Observability

Prometheus metrics at `/metrics`, with no identities in any label — not as a setting, by
construction. OpenTelemetry traces and logs are opt-in and degrade to a no-op when the SDK
is absent:

```bash
docker compose --profile observability up -d   # Collector + Jaeger + Prometheus
```

Shipped dashboards and alert rules are in [`observability/`](observability/).

## Documentation

Full documentation is at **[authzai.dev](https://authzai.dev)**:

| | |
|---|---|
| [Tutorials](https://authzai.dev/tutorials/enroll-your-first-agent) | Learn by doing |
| [How-to guides](https://authzai.dev/how-to/deploy-the-sidecar-pep) | Deploy a PEP, configure CI drift, query a chain |
| [Reference](https://authzai.dev/reference/cli/manifest) | CLI, schemas, API, telemetry surface |
| [Explanation](https://authzai.dev/explanation/architecture-overview) | Why authority narrows, the taint model, the audit model |

Normative wire formats a third party implements against live in [`docs/`](docs/) — the
[canonicalization and binding hash](docs/canonicalization.md) and the [verifier
library](docs/verifier-library.md) contracts, plus the machine-readable schemas in
[`docs/contracts/`](docs/contracts/) that the test suite holds the code to.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Issues and pull requests are welcome.

To report a security vulnerability, **do not open an issue** — see [SECURITY.md](SECURITY.md).

## Licence

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
