"""Refresh previously read requests and dependencies across incremental builds."""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest

from sphinx.ext import viewcode
from sphinx.ext.viewcode import _collect, _shared, _source
from sphinx.util.parallel import parallel_available

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sphinx.application import Sphinx
    from sphinx.environment import BuildEnvironment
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


@pytest.mark.parametrize('parallel', [1, 2])
@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_refreshes_saved_bindings(
    app: SphinxTestApp,
    make_app: Callable[..., SphinxTestApp],
    monkeypatch: pytest.MonkeyPatch,
    parallel: int,
) -> None:
    if parallel == 2 and not parallel_available:
        pytest.skip('requires parallel readers')
    app.parallel = parallel
    module = ModuleType('facade')
    core = importlib.import_module('rewrite_example.core')
    module.__dict__['documented'] = core.helper
    monkeypatch.setitem(sys.modules, 'facade', module)
    _write_api(app, '.. py:function:: documented()\n   :module: facade\n')
    app.build(force_all=True)
    assert 'core.html#helper' in (app.outdir / 'zz-api.html').read_text()

    module.__dict__['documented'] = object()
    app.build()
    assert 'viewcode-link' not in (app.outdir / 'zz-api.html').read_text()
    assert not viewcode.get_source_pages(app)
    assert (app.outdir / '_modules/rewrite_example/core.html').exists()

    # Rehydrate the environment, including a previously unsuccessful binding.
    restored = make_app(
        'html', srcdir=app.srcdir, builddir=app.doctreedir.parent, parallel=parallel
    )
    module.__dict__['documented'] = core.decorated
    restored.build()
    assert 'core.html#decorated' in (restored.outdir / 'zz-api.html').read_text()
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


def test_viewcode_compares_source_once_per_module(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)})
    state = _shared._state(app.env)
    state.sources['virtual'] = _source._normalize(app.srcdir, 'virtual', info)
    state.requests['zz-api'] = {
        _shared._Request('virtual', 'f', f'target-{n}', True) for n in range(40)
    }
    state.bindings['virtual', 'f', True] = _shared._Resolved('virtual', 'f')
    comparisons = 0
    equal = _shared._Snapshot.__eq__

    def compare(snapshot: _shared._Snapshot, other: object) -> bool:
        nonlocal comparisons
        comparisons += 1
        return equal(snapshot, other)

    monkeypatch.setattr(_shared._Snapshot, '__eq__', compare)
    app.connect('viewcode-find-source-info', lambda _app, _module: info)
    docnames: list[str] = []
    _collect.env_before_read_docs(app, app.env, docnames)
    assert not docnames
    assert comparisons == 1


@pytest.mark.sphinx(
    'html',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_retired_provider(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
    filename = app.srcdir / 'provider.py'
    filename.write_text('def f(): pass\n')
    app.connect(
        'viewcode-find-source-info',
        lambda *_: viewcode.SourceInfo(
            filename.read_text(), {'f': ('def', 1, 1)}, filename
        ),
    )
    app.build(force_all=True)
    assert viewcode.get_source_pages(app)
    _write_api(app, 'No requests.\n')
    filename.unlink()
    app.build()
    assert not viewcode.get_source_pages(app)


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_import_refresh_boundary(app: SphinxTestApp) -> None:
    facade = app.srcdir / 'example_facade.py'
    facade.write_text('from rewrite_example.core import helper as f\n')
    _write_api(app, '.. py:function:: f()\n   :module: example_facade\n')
    output = app.outdir / 'zz-api.html'
    app.build(force_all=True)
    assert 'core.html#helper' in output.read_text()

    # The host owns the lifetime of imported modules. A build must not
    # execute their initialization code again.
    facade.write_text('from rewrite_example.core import decorated as f\n')
    app.build()
    assert 'core.html#helper' in output.read_text()

    subprocess.run(
        [
            sys.executable,
            '-m',
            'sphinx',
            '-q',
            '-W',
            '-d',
            app.doctreedir,
            app.srcdir,
            app.outdir,
        ],
        check=True,
    )
    assert 'core.html#decorated' in output.read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_cancelled_reread(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
    info = viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)})
    app.connect('viewcode-find-source-info', lambda *_: info)
    app.build(force_all=True)

    def skip_api(_app: Sphinx, _env: BuildEnvironment, docnames: list[str]) -> None:
        docnames.remove('zz-api')

    app.connect('env-before-read-docs', skip_api)
    info = viewcode.SourceInfo('def f(): return 42\n', {'f': ('def', 1, 1)})
    _write_api(app, 'Would remove the request if reread.\n')
    app.build()
    assert '42' in (app.outdir / '_modules/virtual.html').read_text()
    _check_source_links(app)
    info = viewcode.SourceInfo('# No longer defined.\n', {})
    app.build()
    assert 'virtual.html#f' not in (app.outdir / 'zz-api.html').read_text()
    _check_source_links(app)
