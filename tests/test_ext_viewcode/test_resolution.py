"""Resolve aliases, inherited members and repeated definitions in Python files."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from sphinx.ext.viewcode import _source
from sphinx.pycode import ModuleAnalyzer

if TYPE_CHECKING:
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


def test_viewcode_caches_source_without_filename(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def unavailable(module: str) -> tuple[None, None]:
        calls.append(module)
        return None, None

    monkeypatch.setattr(ModuleAnalyzer, 'get_module_source', unavailable)
    assert _source._acquire(app, 'virtual') is None
    assert _source._acquire(app, 'virtual') is None
    assert calls == ['virtual']
