"""Test the Pygments highlighting bridge."""

from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING
from unittest import mock

import pygments
import pytest
from pygments.formatters.html import HtmlFormatter
from pygments.lexer import RegexLexer
from pygments.style import Style
from pygments.token import Name, Text

from sphinx.highlighting import (
    PygmentsBridge,
    _get_highlighting_fingerprint,
    _highlight_source_html,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from typing import TextIO

    from pygments.token import _TokenType

    from sphinx.testing.util import SphinxTestApp

if tuple(map(int, pygments.__version__.split('.')[:2])) < (2, 21):
    hsw = '&quot;Hello sphinx world&quot;'
else:
    hsw = '"Hello sphinx world"'


class MyLexer(RegexLexer):
    name = 'testlexer'

    tokens = {
        'root': [
            ('a', Name),
            ('b', Text),
        ],
    }


class MyFormatter(HtmlFormatter[str]):
    def format(  # type: ignore[override]
        self,
        tokensource: Iterable[tuple[_TokenType, str]],
        outfile: TextIO,
    ) -> None:
        outfile.writelines(tok[1] for tok in tokensource)


@pytest.mark.parametrize('ending', ['', '\r\n\r\n'])
def test_source_highlighting_lines(ending: str) -> None:
    source = '\r\nvalue = """one\r\ntwo"""' + ending
    opts = {'stripnl': True, 'stripall': True}
    cache: dict[str, str] = {}
    output = _highlight_source_html(
        PygmentsBridge(),
        source,
        'python',
        opts=opts,
        linenos=True,
        read=cache.get,
        write=cache.__setitem__,
    )
    assert opts == {'stripnl': True, 'stripall': True}
    assert list(cache.values()) == [output]
    lines = output.partition('<pre>')[2].partition('</pre>')[0].splitlines()
    assert [html.unescape(re.sub('<[^>]+>', '', line)) for line in lines] == [
        '1',
        '2value = """one',
        '3two"""',
        *(['4'] if ending else []),
    ]
    assert '<span class="s2">two' in lines[2]


@pytest.mark.parametrize('language', ['default', 'python', 'unknown-lexer'])
@mock.patch('sphinx.highlighting.logger')
def test_source_highlighting_recovery(logger: mock.Mock, language: str) -> None:
    write = mock.Mock()
    read = mock.Mock(return_value=None)
    _highlight_source_html(
        PygmentsBridge(),
        'reST ``like`` text',
        language,
        opts={},
        linenos=False,
        read=read,
        write=write,
    )
    write.assert_not_called()
    assert logger.warning.called == (language != 'default')
    assert read.called == (language != 'unknown-lexer')


def test_source_highlighting_fingerprint(monkeypatch: pytest.MonkeyPatch) -> None:
    class ThemeStyle(Style):
        styles = {Name: '#000000'}

    bridge = PygmentsBridge('html', 'alabaster.support.Alabaster')
    fingerprint = _get_highlighting_fingerprint(
        bridge, 'name\n', 'python', linenos=False
    )
    assert fingerprint is not None
    assert fingerprint == _get_highlighting_fingerprint(
        bridge, 'name\n', 'python', linenos=False
    )
    assert fingerprint != _get_highlighting_fingerprint(
        bridge, 'changed\n', 'python', linenos=False
    )
    assert fingerprint != _get_highlighting_fingerprint(
        bridge, 'name\n', 'python', linenos=True
    )
    assert fingerprint != _get_highlighting_fingerprint(
        bridge, 'name\n', 'default', linenos=False
    )

    bridge.formatter_args['style'] = ThemeStyle
    before = _get_highlighting_fingerprint(bridge, 'name\n', 'python', linenos=True)
    monkeypatch.setattr(ThemeStyle, 'background_color', '#123456')
    after = _get_highlighting_fingerprint(bridge, 'name\n', 'python', linenos=True)
    assert before is not None
    assert after is not None
    assert before != after

    monkeypatch.setattr(ThemeStyle, 'line_number_color', '#abcdef')
    changed = _get_highlighting_fingerprint(bridge, 'name\n', 'python', linenos=True)
    assert changed is not None
    assert changed != after


def test_source_highlighting_version(monkeypatch: pytest.MonkeyPatch) -> None:
    bridge = PygmentsBridge('html')
    before = _get_highlighting_fingerprint(bridge, 'name\n', 'python', linenos=False)
    monkeypatch.setattr(pygments, '__version__', 'changed')
    after = _get_highlighting_fingerprint(bridge, 'name\n', 'python', linenos=False)
    assert before is not None
    assert after is not None
    assert before != after


@pytest.mark.parametrize(
    'method',
    [
        'highlight_block',
        '_highlight_block',
        'get_lexer',
        'get_formatter',
        'get_stylesheet',
    ],
)
def test_source_highlighting_override(
    monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    from functools import wraps

    original = getattr(PygmentsBridge, method)

    @wraps(original)
    def replacement(*args: object, **kwargs: object) -> str:
        return 'custom'

    monkeypatch.setattr(PygmentsBridge, method, replacement)
    assert (
        _get_highlighting_fingerprint(
            PygmentsBridge('html'), 'name', 'python', linenos=False
        )
        is None
    )


@pytest.mark.parametrize(
    'options',
    [{'filters': ['codetagify']}, {'stripall': True}, {'tabsize': '4'}],
)
def test_source_highlighting_uncached_options(options: dict[str, object]) -> None:
    assert (
        _get_highlighting_fingerprint(
            PygmentsBridge(), 'name', 'python', linenos=False, opts=options
        )
        is None
    )


def test_source_highlighting_custom_components(monkeypatch: pytest.MonkeyPatch) -> None:
    from sphinx import highlighting

    bridge = PygmentsBridge('html')
    bridge.formatter = MyFormatter
    assert (
        _get_highlighting_fingerprint(bridge, 'name', 'python', linenos=False) is None
    )
    bridge.formatter = HtmlFormatter
    bridge.formatter_args['noclasses'] = True
    assert (
        _get_highlighting_fingerprint(bridge, 'name', 'python', linenos=False) is None
    )
    del bridge.formatter_args['noclasses']
    monkeypatch.setitem(highlighting.lexer_classes, 'python', MyLexer)
    assert (
        _get_highlighting_fingerprint(bridge, 'name', 'python', linenos=False) is None
    )
    monkeypatch.setitem(highlighting.lexers, 'none', MyLexer())
    assert _get_highlighting_fingerprint(bridge, 'name', 'none', linenos=False) is None
    assert _get_highlighting_fingerprint(bridge, 'name', 'guess', linenos=False) is None


def test_source_highlighting_procedural_style() -> None:
    class CustomStyle(Style):
        @classmethod
        def style_for_token(cls, token: object) -> dict[str, object]:
            return {}

    bridge = PygmentsBridge('html')
    bridge.formatter_args['style'] = CustomStyle
    assert (
        _get_highlighting_fingerprint(bridge, 'name', 'python', linenos=False) is None
    )


@pytest.mark.sphinx('html', testroot='root')
def test_add_lexer(app: SphinxTestApp) -> None:
    app.add_lexer('test', MyLexer)

    bridge = PygmentsBridge('html')
    ret = bridge.highlight_block('ab', 'test')
    assert '<span class="n">a</span>b' in ret


def test_detect_interactive() -> None:
    bridge = PygmentsBridge('html')
    blocks = [
        """
        >>> testing()
        True
        """,
    ]
    for block in blocks:
        ret = bridge.highlight_block(block.lstrip(), 'python')
        assert ret.startswith('<div class="highlight">')


def test_lexer_options() -> None:
    bridge = PygmentsBridge('html')
    ret = bridge.highlight_block('//comment', 'php', opts={'startinline': True})
    assert '<span class="c1">//comment</span>' in ret


def test_set_formatter() -> None:
    PygmentsBridge.html_formatter = MyFormatter
    try:
        bridge = PygmentsBridge('html')
        ret = bridge.highlight_block('foo\n', 'python')
        assert ret == 'foo\n'
    finally:
        PygmentsBridge.html_formatter = HtmlFormatter


@mock.patch('sphinx.highlighting.logger')
def test_default_highlight(logger: mock.Mock) -> None:
    bridge = PygmentsBridge('html')

    # default: highlights as python3
    ret = bridge.highlight_block('print "Hello sphinx world"', 'default')
    assert ret == (
        '<div class="highlight"><pre><span></span><span class="nb">print</span> '
        f'<span class="s2">{hsw}</span>\n</pre></div>\n'
    )

    # default: fallbacks to none if highlighting failed
    ret = bridge.highlight_block('reST ``like`` text', 'default')
    assert ret == (
        '<div class="highlight"><pre><span></span>reST ``like`` text\n</pre></div>\n'
    )

    # python: highlights as python3
    ret = bridge.highlight_block('print("Hello sphinx world")', 'python')
    assert ret == (
        '<div class="highlight"><pre><span></span><span class="nb">print</span>'
        '<span class="p">(</span>'
        f'<span class="s2">{hsw}</span>'
        '<span class="p">)</span>\n</pre></div>\n'
    )

    # python3: highlights as python3
    ret = bridge.highlight_block('print("Hello sphinx world")', 'python3')
    assert ret == (
        '<div class="highlight"><pre><span></span><span class="nb">print</span>'
        '<span class="p">(</span>'
        f'<span class="s2">{hsw}</span>'
        '<span class="p">)</span>\n</pre></div>\n'
    )

    # python: raises error if highlighting failed
    ret = bridge.highlight_block('reST ``like`` text', 'python')
    logger.warning.assert_called_with(
        'Lexing literal_block %r as "%s" resulted in an error at token: %r. '
        'Retrying in relaxed mode.',
        'reST ``like`` text',
        'python',
        '`',
        type='misc',
        subtype='highlighting_failure',
        location=None,
    )
