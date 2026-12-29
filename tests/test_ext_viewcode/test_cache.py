"""Reusing highlighted source across builds and recovering from cache errors."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from sphinx import highlighting
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _output, _shared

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
