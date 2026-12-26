"""The layer is a no-op when the OpenTelemetry extra is absent.

``opentelemetry`` is an optional extra. A deployment that never enables telemetry must not need
it installed, which means **nothing in ``agentic_auth.observability`` may import it at module
scope** — and that is an easy invariant to break by accident, because the natural way to write
``context.py`` or ``spans.py`` is with a top-level import.

It broke exactly once during implementation: ``context.py`` imported
``opentelemetry.trace.propagation.tracecontext`` at module scope, and because
``agentic_auth/observability/__init__.py`` imports ``context`` eagerly, importing *anything* in the
package pulled the SDK in. The suite only caught it when the extra was uninstalled.

Rather than depend on someone remembering to run the suite with the extra removed, these tests
block the import in a subprocess. ``tracing.py`` is the one deliberate exception: it subclasses
SDK types, so it cannot be written lazily — and ``__init__`` imports it only inside
``_build_pipeline``, which never runs while telemetry is disabled.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

TRACEPARENT = f"00-{'a' * 32}-{'b' * 16}-01"

# Installed into sys.meta_path so any `import opentelemetry...` raises, simulating a deployment
# that never installed the extra.
BLOCKER = """
import sys

class _Blocker:
    def find_module(self, name, path=None):
        return self.find_spec(name, path)
    def find_spec(self, name, path=None, target=None):
        if name == "opentelemetry" or name.startswith("opentelemetry."):
            raise ImportError(f"blocked for test: {name}")
        return None

sys.meta_path.insert(0, _Blocker())
"""


def _run(body: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", BLOCKER + textwrap.dedent(body)],
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_package_imports_without_opentelemetry() -> None:
    result = _run(
        """
        import agentic_auth.observability as obs
        from agentic_auth.observability import config, context, ids, spans, surface
        print("IMPORTED")
        """
    )
    assert "IMPORTED" in result.stdout, result.stderr


def test_setup_reports_sdk_missing_and_does_not_raise() -> None:
    result = _run(
        """
        from agentic_auth.observability import setup
        from agentic_auth.observability.config import DISABLED_SDK_MISSING, ObservabilityConfig
        cfg = ObservabilityConfig.resolve(
            enabled=True, key="k" * 32, identity_disclosure=False,
            allow_sample_ratio=1.0, service_name="control_plane",
        )
        resolved = setup(resolved=cfg, install_globally=False)
        assert resolved.state == DISABLED_SDK_MISSING, resolved.state
        assert not resolved.enabled
        print("DEGRADED_CLEANLY")
        """
    )
    assert "DEGRADED_CLEANLY" in result.stdout, result.stderr


def test_the_pure_primitives_still_work_without_the_sdk() -> None:
    """Pseudonyms and derived trace ids are standard-library only, so they keep working — which
    is what lets their unit tests run in a deployment without the extra."""
    result = _run(
        """
        from agentic_auth.observability.ids import pseudonym, session_trace_id
        assert len(pseudonym("agent", "agent://x", b"k" * 32)) == 32
        assert session_trace_id("s-1", b"k" * 32) > 0
        print("PRIMITIVES_OK")
        """
    )
    assert "PRIMITIVES_OK" in result.stdout, result.stderr


def test_the_control_plane_app_still_builds_without_the_sdk() -> None:
    """The end-to-end claim: a deployment that never installs the extra still serves."""
    result = _run(
        """
        from agentic_auth.main import create_app
        app = create_app()
        assert app.title
        print("APP_BUILDS")
        """
    )
    assert "APP_BUILDS" in result.stdout, result.stderr


def test_the_sidecar_app_imports_without_the_sdk() -> None:
    """Typing the span parent with `opentelemetry.context.Context` under TYPE_CHECKING must
    not turn `opentelemetry` into a runtime import for the sidecar."""
    result = _run(
        """
        from agentic_auth.sidecar import app
        assert hasattr(app, "build_app")
        print("SIDECAR_IMPORTED")
        """
    )
    assert "SIDECAR_IMPORTED" in result.stdout, result.stderr


def test_tracer_is_a_noop_without_the_sdk() -> None:
    """Call sites use `with tracer().start_as_current_span(...)` unconditionally, so the no-op
    must support the context-manager protocol rather than being None."""
    result = _run(
        """
        from agentic_auth.observability import tracer
        with tracer().start_as_current_span("authz.decide") as span:
            span.set_attribute("authz.hop", 1)
            assert not span.is_recording()
        print("NOOP_TRACER_OK")
        """
    )
    assert "NOOP_TRACER_OK" in result.stdout, result.stderr


# ---------------------------------------------------------------------------------------
# Enforcement points must still forward an allowed call
#
# Importing the apps is not enough: 0.5.0 imported fine without the extra, then refused every
# call as PDP_UNAVAILABLE, because the import that failed was inside the decision step.
# ---------------------------------------------------------------------------------------

ALLOWED_CALL = """
import asyncio, httpx, jwt
from agentic_auth.gateway.config import GatewayConfig
from agentic_auth.sidecar.config import SidecarConfig, Upstream

token = jwt.encode({{"sub": "user:alice", "session_id": "s-1"}}, "k" * 32, algorithm="HS256")
reached = []

async def upstream_body():
    yield b'{{"jsonrpc": "2.0", "id": 1, "result": {{}}}}'

def network(request):
    if request.url.host == "upstream.test":
        reached.append(dict(request.headers))
        return httpx.Response(
            200, headers={{"content-type": "application/json"}}, content=upstream_body()
        )
    if request.url.path == "/v1/authorize":
        return httpx.Response(200, json={{"outcome": "allow", "action_id": "a-1", "hop": 1}})
    if request.url.path == "/v1/token/exchange":
        return httpx.Response(200, json={{"access_token": "narrowed"}})
    raise AssertionError(f"unexpected call to {{request.url}}")

upstream = Upstream("http://upstream.test", "mcp://kb.internal/search", "kb.public")
kind = {kind!r}
if kind == "sidecar":
    from agentic_auth.sidecar.app import build_app
    config = SidecarConfig(pdp_url="http://pdp.test", upstream_map={{"/kb": upstream}})
else:
    if kind == "gateway":
        from agentic_auth.gateway.app import build_app
    else:
        from agentic_auth.boundary.mcp import build_app
        upstream = Upstream("http://upstream.test", None, "kb.public")
    config = GatewayConfig(pdp_url="http://pdp.test", route_table={{(None, "/kb"): upstream}})

call = {{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {{"name": "search"}}}}

async def main():
    outbound = httpx.AsyncClient(transport=httpx.MockTransport(network))
    app = build_app(config.validate(), client=outbound)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://pep.test"
    ) as caller:
        response = await caller.post(
            "/kb",
            json=call,
            headers={{"Authorization": f"Bearer {{token}}", **{headers!r}}},
        )
    assert response.status_code == 200, response.text
    assert "error" not in response.json(), response.text
    assert [h["authorization"] for h in reached] == ["Bearer narrowed"]
    print("FORWARDED")

asyncio.run(main())
"""


@pytest.mark.parametrize("headers", [{}, {"traceparent": TRACEPARENT}], ids=["plain", "traced"])
@pytest.mark.parametrize("kind", ["sidecar", "gateway", "mcp-proxy"])
def test_an_allowed_call_is_forwarded_without_opentelemetry(
    kind: str, headers: dict[str, str]
) -> None:
    result = _run(ALLOWED_CALL.format(kind=kind, headers=headers))
    assert "FORWARDED" in result.stdout, result.stderr[-3000:]


def test_trace_context_is_a_noop_without_opentelemetry() -> None:
    """A key can be configured without the extra, so the session-derived parent has to degrade
    as well as the inbound one."""
    result = _run(
        f"""
        from agentic_auth.observability import extract_parent, inject
        headers = {{"authorization": "Bearer t"}}
        assert inject(headers) is headers
        assert headers == {{"authorization": "Bearer t"}}
        for inbound in ({{}}, {{"traceparent": "{TRACEPARENT}"}}, {{"traceparent": "junk"}}):
            assert extract_parent(inbound, session_id="s-1", key=b"k" * 32) is None
        print("CONTEXT_NOOP")
        """
    )
    assert "CONTEXT_NOOP" in result.stdout, result.stderr
