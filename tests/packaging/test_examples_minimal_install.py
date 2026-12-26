"""The MCP OAuth example works from ``authzai[server]`` alone.

The rest of CI installs the ``otel`` extra, which hid a defect in 0.5.0: without it, every
enforcement point refused every call. This runs an allowed call through the connector proxy in
an environment that really does not have OpenTelemetry.
"""

from __future__ import annotations

import subprocess

import pytest

from tests.packaging.conftest import ROOT

pytestmark = pytest.mark.packaging


def test_the_mcp_oauth_example_runs_without_the_otel_extra(venv_factory, tmp_path) -> None:
    env = venv_factory("server")
    assert not [name for name in env.installed() if name.startswith("opentelemetry")]

    result = subprocess.run(
        # -I: the installed wheel, never the checkout. The example adds its own directory.
        [str(env.python), "-I", str(ROOT / "examples" / "mcp-oauth" / "run_local.py")],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr[-3000:]
    assert "tool result: 3 articles found" in result.stdout, result.stdout + result.stderr[-3000:]
