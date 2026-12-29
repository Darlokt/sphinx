"""Refresh previously read requests and dependencies across incremental builds."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from sphinx.ext.viewcode import _collect, _shared

if TYPE_CHECKING:
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


def test_viewcode_registers_distinct_dependencies(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    filename = Path(app.srcdir / 'source.py')
    binding = _shared._Resolved('virtual', 'f', dependencies=(filename,))
    snapshot = _shared._Snapshot('def f(): pass\n', {}, filename, None)
    calls: list[Path] = []
    note_dependency = app.env.note_dependency

    def note(path: Path, *, docname: str | None = None) -> None:
        calls.append(path)
        note_dependency(path, docname=docname)

    monkeypatch.setattr(app.env, 'note_dependency', note)
    _collect._note_dependencies(app.env, 'zz-api', binding, snapshot)
    _collect._note_dependencies(app.env, 'zz-api', binding, snapshot)
    assert calls == [filename]
    assert filename in app.env.dependencies['zz-api']
