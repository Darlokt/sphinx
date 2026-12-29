"""Refresh previously read requests and dependencies across incremental builds."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from sphinx.ext import viewcode
from sphinx.ext.viewcode import _collect, _shared

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_incremental_requests(app: SphinxTestApp) -> None:
    _write_api(app, '.. autoclass:: rewrite_example.Widget\n')
    app.build(force_all=True)
    module = app.outdir / '_modules/rewrite_example/core.html'
    assert module.is_file()
    assert not (app.outdir / '.sphinx-viewcode.json').exists()
    foreign = app.outdir / '_modules/foreign.html'
    foreign.write_text('owned by another extension')
    _write_api(
        app,
        '.. autoclass:: rewrite_example.Widget\n\n.. autofunction:: rewrite_example.core.helper\n',
    )
    app.build()
    assert 'id="helper"' in module.read_text()
    _check_source_links(app)
    _write_api(app, 'No source requests.\n')
    app.build()
    assert not viewcode.get_source_pages(app)
    assert 'viewcode-link' not in (app.outdir / 'zz-api.html').read_text()
    assert module.exists()
    assert foreign.read_text() == 'owned by another extension'


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_source_only_changes(app: SphinxTestApp) -> None:
    _write_api(app, '.. autofunction:: rewrite_example.core.helper\n')
    app.build(force_all=True)
    filename = app.srcdir / 'rewrite_example/core.py'
    assert filename in app.env.dependencies['zz-api']
    filename.write_text(
        filename.read_text().replace('"""A helper."""', '"""A changed helper."""')
    )
    app.build()
    assert (
        'changed helper'
        in (app.outdir / '_modules/rewrite_example/core.html').read_text()
    )
    _check_source_links(app)


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_follow_option_rebuild(
    app: SphinxTestApp, make_app: Callable[..., SphinxTestApp]
) -> None:
    _write_api(app, '.. autoclass:: rewrite_example.Widget\n')
    app.build(force_all=True)
    assert 'core.html#Widget' in (app.outdir / 'zz-api.html').read_text()
    restored = make_app(
        'html',
        srcdir=app.srcdir,
        builddir=app.doctreedir.parent,
        confoverrides={'viewcode_follow_imported_members': False},
    )
    restored.build()
    assert 'viewcode-link' not in (restored.outdir / 'zz-api.html').read_text()
    assert not viewcode.get_source_pages(restored)


@pytest.mark.sphinx('singlehtml')
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_cached_builder_switch(
    app: SphinxTestApp, make_app: Callable[..., SphinxTestApp]
) -> None:
    _write_api(app, '.. autoclass:: rewrite_example.Widget\n')
    app.build(force_all=True)
    assert 'viewcode-link' not in (app.outdir / 'index.html').read_text()
    restored = make_app('html', srcdir=app.srcdir, builddir=app.doctreedir.parent)
    restored.build(force_all=True)
    assert 'core.html#Widget' in (restored.outdir / 'zz-api.html').read_text()
    _check_source_links(restored)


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
