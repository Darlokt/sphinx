"""Render source pages and validate selected source ranges."""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from sphinx.builders.dummy import DummyBuilder
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _html, _shared

from tests.test_ext_viewcode._support import (
    _ViewcodeHTML,
    _write_api,
)

if TYPE_CHECKING:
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
    testroot='basic',
    srcdir='viewcode-physical-lines',
    confoverrides={
        'extensions': ['sphinx.ext.viewcode'],
        'viewcode_follow_imported_members': False,
        'viewcode_line_numbers': True,
    },
)
def test_viewcode_physical_lines(app: SphinxTestApp) -> None:
    (app.srcdir / 'index.rst').write_text('.. py:function:: f()\n   :module: virtual\n')
    code = 'a = "foo\u2028bar"\n# before\fafter\ndef f(): pass\n'
    app.connect('viewcode-find-source', lambda *_: (code, {'f': ('def', 3, 3)}))
    app.build()
    source = (app.outdir / '_modules/virtual.html').read_text(encoding='utf-8')
    before, block = source.split('<div class="viewcode-block" id="f">')
    assert 'foo\u2028bar' in before
    assert 'before\fafter' in before
    assert 'def f(): pass' in re.sub('<[^>]+>', '', block.partition('</div>')[0])
