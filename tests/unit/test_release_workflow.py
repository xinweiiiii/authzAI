"""The release workflow's image name is one a registry accepts.

It was derived from the repository name until the repository was renamed to ``authzAI``. Image
names must be lowercase, so the next release would have failed at the image step, after or
alongside the PyPI upload, which cannot be repeated for a version.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def test_the_image_name_is_a_valid_published_reference() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
    image = workflow["env"]["IMAGE"]

    assert re.fullmatch(r"ghcr\.io(/[a-z0-9]+([._-][a-z0-9]+)*)+", image), image
    assert f"`{image}:X.Y.Z`" in (ROOT / "RELEASING.md").read_text()
