"""Render source pages and validate selected source ranges."""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from sphinx.builders.dummy import DummyBuilder
from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _html, _shared
from sphinx.util.parallel import parallel_available

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _ViewcodeHTML,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx('dummy')
def test_viewcode_html_format_without_output_paths(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A builder can consume HTML without writing standalone files.
    monkeypatch.setattr(DummyBuilder, 'format', 'html')
    _write_api(app, 'No requests.\n')
    app.build()
    assert not viewcode.get_source_pages(app)
    _write_api(app, '.. py:function:: f()\n   :module: preview\n')
    app.connect('viewcode-follow-imported', lambda *_: 'preview')
    app.connect(
        'viewcode-find-source', lambda *_: ('def f(): pass', {'f': ('def', 1, 1)})
    )
    app.build()
    assert viewcode.get_source_pages(app) == {'preview': '_modules/preview'}
    assert not app.warning.getvalue()


@pytest.mark.parametrize('parallel', [1, 2])
@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.sphinx(
    'html',
    freshenv=True,
    confoverrides={'viewcode_follow_imported_members': False, 'html_theme': 'basic'},
)
def test_viewcode_unused_provider_ranges(
    app: SphinxTestApp,
    make_app: Callable[..., SphinxTestApp],
    parallel: int,
    legacy: bool,
    merged_batches: list[set[str]],
) -> None:
    if parallel == 2 and not parallel_available:
        pytest.skip('requires parallel readers')
    app.parallel = parallel
    _write_api(app, '.. py:function:: used()\n   :module: virtual\n')
    (app.srcdir / 'filler-1.rst').write_text(
        'First\n=====\n\n.. py:function:: used()\n   :module: virtual\n   :no-index:\n'
    )
    tags: dict[str, viewcode.SourceTag] = {
        'used': ('def', 1, 1),
        'inherited': ('def', 100, 110),
        'builtin': ('def', 0, 0),
        'inverted': ('def', 2, 1),
        'crossing1': ('def', 2, 3),
        'crossing2': ('def', 3, 4),
    }

    def source(
        _app: Sphinx, _module: str
    ) -> viewcode.SourceInfo | tuple[str, dict[str, viewcode.SourceTag]]:
        code = 'def used(): pass\n# second\n# third\n# fourth\n'
        return (code, tags) if legacy else viewcode.SourceInfo(code, tags)

    event = 'viewcode-find-source' if legacy else 'viewcode-find-source-info'
    app.connect(event, source)
    app.build(force_all=True)
    assert not app.warning.getvalue()
    output = app.outdir / '_modules/virtual.html'
    previous = output.read_bytes()
    assert b'id="used"' in previous
    assert b'id="inherited"' not in previous
    snapshot = _shared._state(app.env).sources['virtual']
    assert snapshot is not None
    assert snapshot.tags == tags
    _check_source_links(app)
    if parallel == 2:
        assert any('zz-api' in batch for batch in merged_batches)
        assert any('filler-1' in batch for batch in merged_batches)
        assert not any({'zz-api', 'filler-1'} <= batch for batch in merged_batches)

    app.cleanup()
    restored = make_app(
        'html',
        srcdir=app.srcdir,
        builddir=app.doctreedir.parent,
        parallel=parallel,
        confoverrides={
            'viewcode_follow_imported_members': False,
            'html_theme': 'basic',
        },
    )
    restored.connect(event, source)
    restored.build()
    assert not restored.warning.getvalue()
    assert output.read_bytes() == previous
    _check_source_links(restored)


@pytest.fixture(params=[('def', 1, 3), ('def', 10, 12)], ids=['crossing', 'outside'])
def invalid_ranges(app: SphinxTestApp, request: pytest.FixtureRequest) -> None:
    _write_api(
        app,
        '.. py:function:: first()\n   :module: virtual\n\n'
        '.. py:function:: second()\n   :module: virtual\n',
    )
    info = viewcode.SourceInfo(
        'line\n' * 4,
        {'first': request.param, 'second': ('def', 2, 4)},
        lexer='none',
    )
    app.connect('viewcode-find-source-info', lambda _app, _module: info)


@pytest.mark.sphinx('html', confoverrides={'viewcode_follow_imported_members': False})
@pytest.mark.usefixtures('invalid_ranges')
def test_viewcode_range_errors_precede_output(app: SphinxTestApp) -> None:
    with pytest.raises(ExtensionError, match=r'Invalid viewcode source.*virtual'):
        app.build(force_all=True)
    assert not list(app.outdir.rglob('*.html'))


@pytest.mark.parametrize(
    'builder',
    [
        pytest.param('text', marks=pytest.mark.sphinx('text')),
        pytest.param('singlehtml', marks=pytest.mark.sphinx('singlehtml')),
        pytest.param('epub', marks=pytest.mark.sphinx('epub')),
    ],
)
@pytest.mark.sphinx(confoverrides={'viewcode_follow_imported_members': False})
@pytest.mark.usefixtures('invalid_ranges')
def test_viewcode_unsupported_builder_ranges(app: SphinxTestApp, builder: str) -> None:
    assert app.builder.name == builder
    app.build(force_all=True)
    assert viewcode.get_source_pages(app) == {}
    assert not (app.outdir / '_modules').exists()


def test_viewcode_decorates_backlinks_with_builder_uris() -> None:
    version = 0

    def relative_uri(source: str, destination: str) -> str:
        assert source == '_modules/virtual'
        return f'../{destination}.html?version={version}&custom=true'

    app = cast(
        'Sphinx',
        SimpleNamespace(
            builder=SimpleNamespace(
                get_relative_uri=relative_uri,
                _document_fragment=lambda docname, target: target,
            )
        ),
    )
    tags: dict[str, viewcode.SourceTag] = {
        'first<&"': ('def', 1, 1),
        'second': ('def', 2, 2),
        'third': ('def', 3, 3),
        'unlinked': ('def', 4, 4),
    }
    page = _shared._Page(
        _shared._Snapshot('line\n' * 4, tags, None, None),
        tags,
        {
            'first<&"': ('api', 'target one<&"'),
            'second': ('api', 'second'),
            'third': ('guide/usage', 'third'),
        },
    )
    for version in (1, 2):
        body = _html._decorate_source(
            app, 'virtual', page, '<div><pre>line\nline\nline\nline\n</pre></div>'
        )
        parser = _ViewcodeHTML()
        parser.feed(body)
        assert parser.ids == set(tags)
        assert parser.links == [
            (
                f'../api.html?version={version}&custom=true#target%20one%3C%26%22',
                'viewcode-back',
            ),
            (f'../api.html?version={version}&custom=true#second', 'viewcode-back'),
            (
                f'../guide/usage.html?version={version}&custom=true#third',
                'viewcode-back',
            ),
        ]
        assert '&amp;custom=true' in body
        assert 'id="first&lt;&amp;&quot;"' in body


@pytest.mark.sphinx(
    'html',
    freshenv=True,
    confoverrides={
        'viewcode_follow_imported_members': False,
        'viewcode_line_numbers': True,
    },
)
def test_viewcode_physical_lines(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
    code = 'a = "foo\u2028bar"\n# before\fafter\ndef f(): pass\n'
    app.connect(
        'viewcode-find-source-info',
        lambda *_: viewcode.SourceInfo(code, {'f': ('def', 3, 3)}, lexer='python'),
    )
    for force in (True, False):
        app.build(force_all=force)
        source = (app.outdir / '_modules/virtual.html').read_text()
        before, block = source.split('<div class="viewcode-block" id="f">')
        assert 'foo\u2028bar' in before
        assert 'before\fafter</span>' in before
        assert 'def f(): pass' in re.sub('<[^>]+>', '', block.partition('</div>')[0])
        _check_source_links(app)
