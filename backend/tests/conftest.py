"""Shared fixtures."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _no_admin_static(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Never mount a locally built `admin/out`: its catch-all `/` mount would swallow routes
    that tests add after `create_app`. Static-mount tests pass `admin_dist_dir` explicitly."""
    missing: Path = tmp_path_factory.getbasetemp() / "no-admin-dist"
    monkeypatch.setenv("ADMIN_DIST_DIR", str(missing))
