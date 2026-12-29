"""Preserve physical source lines, lexer options and highlighter dispatch."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from sphinx import highlighting
from sphinx.builders.html import StandaloneHTMLBuilder
from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _html, _shared

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any
    from unittest.mock import Mock

    from pygments.token import _TokenType

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx(
    'html',
    freshenv=True,
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_preserves_highlight_coordinates(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
    app.config.highlight_options = {'javascript': {'stripall': True, 'stripnl': True}}
    app.connect(
        'viewcode-find-source-info',
        lambda *_: viewcode.SourceInfo(
            '\r\n\rfunction f() {}\n', {'f': ('def', 3, 3)}, lexer='javascript'
        ),
    )
    app.build(force_all=True)
    assert 'virtual.html#f' in (app.outdir / 'zz-api.html').read_text()
    source = (app.outdir / '_modules/virtual.html').read_text()
    assert source.count('id="f"') == 1
    assert '../zz-api.html#virtual.f' in source
    assert source.index('id="f"') < source.index('function', source.index('<pre>'))
    assert app.config.highlight_options['javascript'] == {
        'stripall': True,
        'stripnl': True,
    }
    _check_source_links(app)


@pytest.mark.parametrize('language', ['default', 'py', 'python', 'none'])
def test_viewcode_highlight_options(
    app: SphinxTestApp, language: str, highlight_spy: Mock
) -> None:
    snapshot = _shared._Snapshot('a\tb\n', {}, None, language)
    for width in (4, 8, 8):
        app.config.highlight_options = {language: {'tabsize': width}}
        body = _html._highlight_source(app, snapshot)
        assert 'a' + ' ' * (width - 1) + 'b' in re.sub('<[^>]+>', '', body)
    assert [call.args[1].tabsize for call in highlight_spy.call_args_list] == [4, 8, 8]


def test_viewcode_silent_highlight_retry(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch, highlight_spy: Mock
) -> None:
    from pygments.lexer import Lexer
    from pygments.token import Name

    from sphinx.highlighting import lexer_classes

    class CustomText(Lexer):
        def get_tokens_unprocessed(
            self, text: str
        ) -> Iterator[tuple[int, _TokenType, str]]:
            yield 0, Name, text

    snapshot = _shared._Snapshot('reST ``like`` text\n', {}, None, 'default')
    plain = _html._highlight_source(app, snapshot)
    with monkeypatch.context() as patch:
        patch.setitem(lexer_classes, 'none', CustomText)
        for _ in range(2):
            assert '<span class="n">' in _html._highlight_source(app, snapshot)
    assert _html._highlight_source(app, snapshot) == plain
    assert highlight_spy.call_count == 8  # Four attempts, each with a retry.
    assert not list((app.doctreedir / 'viewcode').rglob('*.json'))
    assert not app.warning.getvalue()


@pytest.mark.sphinx(
    'html',
    confoverrides={'viewcode_follow_imported_members': False},
)
@pytest.mark.parametrize('component', ['instance', 'subclass', 'formatter', 'lexer'])
def test_viewcode_custom_highlight_dispatch(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch, component: str
) -> None:
    from pygments.formatters.html import HtmlFormatter
    from pygments.lexer import Lexer
    from pygments.token import Name

    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
    app.connect(
        'viewcode-find-source-info',
        lambda *_: viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)}),
    )
    app.build(force_all=True)
    assert isinstance(app.builder, StandaloneHTMLBuilder)
    builder = app.builder
    calls = 0

    def marker() -> str:
        nonlocal calls
        calls += 1
        return f'custom-{calls}'

    def custom(code: str, lang: str, **kwargs: Any) -> str:
        return f'<div class="{marker()}"><pre>{code}</pre></div>'

    class CustomBridge(highlighting.PygmentsBridge):
        def highlight_block(self, *args: Any, **kwargs: Any) -> str:
            return custom(*args, **kwargs)

    class CustomFormatter(HtmlFormatter[str]):
        def __init__(self, **options: Any) -> None:
            # The builder also constructs formatters for the stylesheet.
            if 'linenos' in options:
                options['cssclass'] = marker()
            super().__init__(**options)

    class CustomLexer(Lexer):
        def get_tokens_unprocessed(
            self, text: str
        ) -> Iterator[tuple[int, _TokenType, str]]:
            yield 0, Name, marker() + text

    def override(_app: Sphinx) -> list[object]:
        if component == 'instance':
            monkeypatch.setattr(builder.highlighter, 'highlight_block', custom)
        elif component == 'subclass':
            builder.highlighter = CustomBridge()
        elif component == 'formatter':
            builder.highlighter.formatter = CustomFormatter
        else:
            monkeypatch.delitem(highlighting.lexer_classes, 'python')
            app.add_lexer('python', CustomLexer)
        return []

    app.connect('html-collect-pages', override, priority=100)
    for count in (1, 2):
        app.build()
        assert f'custom-{count}' in (app.outdir / '_modules/virtual.html').read_text()
        _check_source_links(app)


def test_viewcode_rejects_lost_lines(app: SphinxTestApp) -> None:
    snapshot = _shared._Snapshot('\nline\n', {}, None, 'none')
    page = _shared._Page(snapshot, {'f': ('def', 2, 2)})
    with pytest.raises(ExtensionError, match=r'PygmentsBridge.*virtual'):
        _html._decorate_source(app, 'virtual', page, '<pre>line\n</pre>')


@pytest.mark.sphinx(
    'html',
    confoverrides={'highlight_options': {'tabsize': 4, 'stripall': True}},
)
def test_viewcode_legacy_highlight_options(app: SphinxTestApp) -> None:
    snapshot = _shared._Snapshot('\na\tb\n', {}, None, None)
    body = _html._highlight_source(app, snapshot)
    assert '\na   b\n' in re.sub('<[^>]+>', '', body)
    assert app.config.highlight_options['default']['stripall'] is True
