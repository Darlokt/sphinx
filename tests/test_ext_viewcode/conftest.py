"""Shared fixtures for viewcode build tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

    from sphinx.testing.util import SphinxTestApp


@pytest.fixture
def sphinx_test_tempdir(tmp_path: Path) -> Path:
    """Isolate output and doctree caches between parameterized builds."""
    return tmp_path


@pytest.fixture
def merged_batches(app: SphinxTestApp) -> list[set[str]]:
    batches: list[set[str]] = []
    app.connect(
        'env-merge-info',
        lambda _app, _env, docs, _other: batches.append(set(docs)),
    )
    return batches
