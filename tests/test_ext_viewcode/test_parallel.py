"""Document ownership, agreement and conflicts across reader batches."""

from __future__ import annotations

import os
import pickle
from copy import copy
from typing import TYPE_CHECKING

import pytest

from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _collect, _shared
from sphinx.util.parallel import parallel_available

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx(
    'html',
    freshenv=True,
    confoverrides={'viewcode_follow_imported_members': False},
    parallel=2,
)
@pytest.mark.skipif(
    not parallel_available, reason='parallel readers require multiprocessing on POSIX'
)
@pytest.mark.parametrize('conflict', [False, True])
def test_viewcode_parallel_snapshots(app: SphinxTestApp, conflict: bool) -> None:
    _write_api(app, '.. py:function:: second()\n   :module: virtual\n')
    (app.srcdir / 'filler-1.rst').write_text(
        'First\n=====\n\n.. py:function:: first()\n   :module: virtual\n'
    )

    def source(app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        if app.env.docname == 'filler-1' and not conflict:
            return None
        code = 'def first(): pass\ndef second(): pass\n'
        if app.env.docname == 'filler-1':
            code += '# conflicting worker\n'
        return viewcode.SourceInfo(
            code, {'first': ('def', 1, 1), 'second': ('def', 2, 2)}
        )

    app.connect('viewcode-find-source-info', source)
    if conflict:
        with pytest.raises(ExtensionError, match=r'Conflicting viewcode.*virtual'):
            app.build(force_all=True)
    else:
        app.build(force_all=True)
        assert not app.warning.getvalue()
        _check_source_links(app)
        assert 'virtual.html#first' in (app.outdir / 'filler-1.html').read_text()


@pytest.mark.parametrize('order', [('one', 'two'), ('two', 'one')])
def test_viewcode_merge_batch_ownership(
    app: SphinxTestApp, order: tuple[str, str]
) -> None:
    state = _shared._state(app.env)
    retained = _shared._Request('retained', 'f', 'retained.f', True)
    state.requests['untouched'] = {retained}
    snapshot = _shared._Snapshot('def f(): pass\n', {'f': ('def', 1, 1)}, None, None)
    for docname in order:
        other = copy(app.env)
        incoming = _shared._State()
        request = _shared._Request('shared', 'f', f'{docname}.f', True)
        incoming.requests = {docname: {request}, 'untouched': set()}
        incoming.bindings = {request.source_key: _shared._Resolved('shared', 'f')}
        incoming.fresh_bindings = {request.source_key}
        incoming.sources = {'shared': snapshot}
        incoming.fresh = {'shared'}
        other.__dict__['_viewcode_state'] = incoming
        _collect.env_merge_info(app, app.env, {docname}, other)
        _collect.env_merge_info(app, app.env, {docname}, other)
    assert state.requests['untouched'] == {retained}
    assert set(state.requests) == {'one', 'two', 'untouched'}
    assert state.sources['shared'] == snapshot
    # A worker that no longer has requests for this document must clear
    # the previous owner, even if the environment contains inherited data.
    empty = copy(app.env)
    empty.__dict__['_viewcode_state'] = _shared._State()
    _collect.env_merge_info(app, app.env, {'one'}, empty)
    assert 'one' not in state.requests
    assert state.requests['two']
    _collect.env_purge_doc(app, app.env, 'two')
    assert set(state.requests) == {'untouched'}


@pytest.mark.sphinx('html', freshenv=True, parallel=2)
@pytest.mark.skipif(not parallel_available, reason='requires parallel readers')
@pytest.mark.parametrize('available', [False, True])
def test_viewcode_consumes_current_worker_bindings(
    app: SphinxTestApp, available: bool
) -> None:
    _write_api(app, '.. py:function:: documented()\n   :module: facade\n')
    parent_pid = os.getpid()
    parent_calls: list[str] = []

    def resolve(
        _app: Sphinx, _module: str, fullname: str
    ) -> viewcode.SourceLocation | None:
        if os.getpid() == parent_pid:
            parent_calls.append(fullname)
        else:
            (app.srcdir / f'resolved-{os.getpid()}').write_text(fullname)
        return viewcode.SourceLocation('virtual', 'implemented') if available else None

    app.connect('viewcode-resolve-source', resolve)
    app.connect(
        'viewcode-find-source-info',
        lambda _app, _module: viewcode.SourceInfo(
            'def implemented(): pass\n', {'implemented': ('def', 1, 1)}
        ),
    )
    app.build(force_all=True)
    assert list(app.srcdir.glob('resolved-*')), 'source resolution must run in workers'
    assert parent_calls == []
    assert bool(viewcode.get_source_pages(app)) == available
    (node,) = app.env.get_doctree('zz-api').findall(viewcode.viewcode_anchor)
    request = pickle.loads(pickle.dumps(node['request']))
    assert not hasattr(request, 'source')
    assert request.module == 'facade'
    _check_source_links(app)


@pytest.mark.sphinx('html', freshenv=True, parallel=2)
@pytest.mark.skipif(not parallel_available, reason='requires parallel readers')
@pytest.mark.parametrize('missing', [False, True])
def test_viewcode_conflicting_worker_bindings(
    app: SphinxTestApp, missing: bool
) -> None:
    description = '.. py:function:: documented()\n   :module: facade\n   :no-index:\n'
    _write_api(app, description)
    (app.srcdir / 'filler-1.rst').write_text('First\n=====\n\n' + description)

    def resolve(
        app: Sphinx, _module: str, _fullname: str
    ) -> viewcode.SourceLocation | None:
        if app.env.docname == 'filler-1':
            return None if missing else viewcode.SourceLocation('virtual', 'first')
        return viewcode.SourceLocation('virtual', 'second')

    app.connect('viewcode-resolve-source', resolve)
    app.connect(
        'viewcode-find-source-info',
        lambda _app, _module: viewcode.SourceInfo(
            'def first(): pass\ndef second(): pass\n',
            {'first': ('def', 1, 1), 'second': ('def', 2, 2)},
        ),
    )
    with pytest.raises(
        ExtensionError, match=r'Conflicting viewcode.*facade.documented'
    ):
        app.build(force_all=True)


def test_viewcode_refreshes_retained_owner(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: facade\n')
    (app.srcdir / 'filler-1.rst').write_text(
        'First\n=====\n\n.. py:function:: f()\n   :module: other\n'
    )
    app.connect('viewcode-follow-imported', lambda *_: 'virtual')
    info = viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)})
    app.connect('viewcode-find-source-info', lambda *_: info)
    app.build(force_all=True)
    _write_api(app, 'No requests.\n')
    info = viewcode.SourceInfo('def f(): return 42\n', {'f': ('def', 1, 1)})
    app.build()
    page = (app.outdir / '_modules/virtual.html').read_text()
    assert '42' in page
    assert '../filler-1.html#other.f' in page
    assert 'virtual.html#f' not in (app.outdir / 'zz-api.html').read_text()
    _check_source_links(app)
