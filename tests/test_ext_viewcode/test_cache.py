"""Reusing highlighted source across builds and recovering from cache errors."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from sphinx import highlighting
from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _html, _output, _shared
from sphinx.util.parallel import parallel_available

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from typing import Any
    from unittest.mock import Mock

    from docutils.nodes import Node

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_highlight_cache(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch, highlight_spy: Mock
) -> None:
    _write_api(app, '.. autofunction:: rewrite_example.core.helper\n')
    app.build(force_all=True)
    artifacts = list((app.doctreedir / 'viewcode' / 'highlight-v1').glob('*.json'))
    assert artifacts
    assert highlight_spy.call_count == 1
    artifact = artifacts[0]
    timestamp = artifact.stat().st_mtime_ns
    source = app.outdir / '_modules/rewrite_example/core.html'
    before = source.read_bytes()
    app.build()
    assert source.read_bytes() == before
    assert highlight_spy.call_count == 1
    assert artifact.stat().st_mtime_ns == timestamp
    for damaged in (
        'not json',
        '{"identity": "wrong"}',
        artifact.read_text().replace('span', 'broken'),
    ):
        artifact.write_text(damaged)
        count = highlight_spy.call_count
        app.build()
        assert highlight_spy.call_count == count + 1
        assert source.read_bytes() == before
    monkeypatch.setattr(
        highlighting, '_get_highlighting_fingerprint', lambda *a, **kw: None
    )
    app.build()
    assert source.read_bytes() == before
    assert not artifact.exists()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    freshenv=True,
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_cache_inputs(app: SphinxTestApp, highlight_spy: Mock) -> None:
    _write_api(app, '.. py:function:: thing()\n   :module: virtual\n')
    code = 'def first(): pass\ndef second(): pass\n'
    line = 1
    lexer = 'python'
    filename = app.srcdir / 'first.py'
    filename.write_text(code)

    def source(_app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        if module == 'virtual':
            return viewcode.SourceInfo(
                code, {'thing': ('def', line, line)}, filename, lexer
            )
        return None

    app.connect('viewcode-find-source-info', source)
    app.build(force_all=True)
    assert highlight_spy.call_count == 1
    output = app.outdir / '_modules/virtual.html'
    first = output.read_text()
    assert first.index('id="thing"') < first.index('first')

    line = 2
    app.build()
    assert highlight_spy.call_count == 1
    second = output.read_text()
    assert second.index('id="thing"') > second.index('first')

    filename = app.srcdir / 'second.py'
    filename.write_text(code)
    app.build()
    assert highlight_spy.call_count == 1
    assert filename in app.env.dependencies['zz-api']

    lexer = 'none'
    app.build()
    assert highlight_spy.call_count == 2

    app.config.viewcode_line_numbers = True
    app.build()
    assert highlight_spy.call_count == 3

    code = 'def changed(): pass\ndef second(): pass\n'
    app.build()
    assert highlight_spy.call_count == 4
    assert highlight_spy.call_args.args[0] == code
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    freshenv=True,
    confoverrides={
        'viewcode_follow_imported_members': False,
        'suppress_warnings': ['misc.highlighting_failure'],
    },
)
def test_viewcode_cache_preserves_warnings(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: thing()\n   :module: virtual\n')

    def source(_app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        if module == 'virtual':
            return viewcode.SourceInfo(
                'reST ``like`` text\n', {'thing': ('def', 1, 1)}, lexer='python'
            )
        return None

    app.connect('viewcode-find-source-info', source)
    app.build(force_all=True)
    assert not app.warning.getvalue()
    assert not list((app.doctreedir / 'viewcode' / 'highlight-v1').glob('*.json'))
    app.config.suppress_warnings = []
    app.build()
    assert (
        'highlighting_failure' in app.warning.getvalue()
        or 'Retrying in relaxed mode' in app.warning.getvalue()
    )
    assert not list((app.doctreedir / 'viewcode' / 'highlight-v1').glob('*.json'))


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_cache_io_failure(app: SphinxTestApp) -> None:
    _write_api(app, '.. autofunction:: rewrite_example.core.helper\n')
    (app.doctreedir / 'viewcode').write_text('not a directory')
    app.build(force_all=True)
    app.build()
    assert not app.warning.getvalue()
    assert 'core.html#helper' in (app.outdir / 'zz-api.html').read_text()
    _check_source_links(app)


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_cache_runs_page_hooks(app: SphinxTestApp) -> None:
    _write_api(app, '.. autofunction:: rewrite_example.core.helper\n')
    seen: list[str] = []

    def context(
        _app: Sphinx,
        name: str,
        template: str,
        context: dict[str, Any],
        doctree: Node | None,
    ) -> None:
        if name == '_modules/rewrite_example/core':
            seen.append(name)
            context['body'] += f'<p>Invocation {len(seen)}</p>'

    app.connect('html-page-context', context)
    app.build(force_all=True)
    foreign = app.doctreedir / 'viewcode' / 'highlight-v1' / 'notes.txt'
    foreign.write_text('preserve')
    (artifact,) = foreign.parent.glob('*.json')
    run = _shared._run(app)
    run.highlight_keys.clear()
    _output.build_finished(app, RuntimeError())
    assert artifact.exists()
    run.collected = False
    _output.build_finished(app, None)
    assert artifact.exists()
    app.build()
    assert len(seen) == 2
    assert (
        'Invocation 2'
        in (app.outdir / '_modules/rewrite_example/core.html').read_text()
    )
    _write_api(app, 'No requests.\n')
    app.build()
    assert not list(foreign.parent.glob('*.json'))
    assert foreign.read_text() == 'preserve'


def test_viewcode_highlight_cache_unicode(app: SphinxTestApp) -> None:
    snapshot = _shared._Snapshot('text\ud800\n', {}, None, 'none')
    first = _html._highlight_source(app, snapshot)
    second = _html._highlight_source(app, snapshot)
    assert first == second
    assert 'text\ud800' in first


@pytest.mark.sphinx(
    'html',
    freshenv=True,
    parallel=2,
    confoverrides={'viewcode_follow_imported_members': False},
)
@pytest.mark.skipif(not parallel_available, reason='requires POSIX parallel readers')
def test_viewcode_warm_cache_preserves_conflicts(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: thing()\n   :module: virtual\n')
    (app.srcdir / 'filler-1.rst').write_text(
        'Other\n=====\n\n.. py:function:: other()\n   :module: virtual\n'
    )
    changed = False

    def source(_app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        if module == 'virtual':
            line = 2 if changed and app.env.docname == 'filler-1' else 1
            return viewcode.SourceInfo(
                'def first(): pass\ndef second(): pass\n',
                {'thing': ('def', line, line), 'other': ('def', 2, 2)},
            )
        return None

    app.connect('viewcode-find-source-info', source)
    app.build(force_all=True)
    assert list((app.doctreedir / 'viewcode' / 'highlight-v1').glob('*.json'))
    changed = True
    for docname in ('zz-api', 'filler-1'):
        path = app.srcdir / f'{docname}.rst'
        path.write_text(path.read_text() + '\nChanged.\n')
    with pytest.raises(ExtensionError, match='Conflicting viewcode source snapshots'):
        app.build(force_all=True)
