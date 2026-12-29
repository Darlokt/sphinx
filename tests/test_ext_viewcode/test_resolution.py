"""Resolve aliases, inherited members and repeated definitions in Python files."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING
from zipfile import ZipFile

import pytest

from sphinx.ext.viewcode import _source
from sphinx.pycode import ModuleAnalyzer

from tests.test_ext_viewcode._support import (
    _write_api,
)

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


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_zip_dependency(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = app.srcdir / 'source.zip'
    with ZipFile(archive, 'w') as package:
        package.writestr('viewcode_zipped.py', 'def f(): pass\n')
    monkeypatch.syspath_prepend(str(archive))
    _write_api(app, '.. py:function:: f()\n   :module: viewcode_zipped\n')
    app.build()
    assert archive in app.env.dependencies['zz-api']
    assert archive / 'viewcode_zipped.py' not in app.env.dependencies['zz-api']
    reads: list[str] = []
    app.connect('source-read', lambda _app, docname, _source: reads.append(docname))
    app.build()
    assert reads == []
    with ZipFile(archive, 'w') as package:
        package.writestr('viewcode_zipped.py', 'def f(): return 42\n')
    importlib.invalidate_caches()
    app.build()
    assert reads == ['zz-api']
    assert '42' in (app.outdir / '_modules/viewcode_zipped.html').read_text()
