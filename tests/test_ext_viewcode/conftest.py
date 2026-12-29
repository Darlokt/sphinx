"""Shared fixtures for viewcode build tests."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import Mock

import pygments
import pytest

from sphinx import highlighting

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


@pytest.fixture
def highlight_spy(monkeypatch: pytest.MonkeyPatch) -> Mock:
    # Observe the engine without replacing the bridge methods under test.
    spy = Mock(wraps=pygments.highlight)
    monkeypatch.setattr(highlighting, 'highlight', spy)
    return spy
