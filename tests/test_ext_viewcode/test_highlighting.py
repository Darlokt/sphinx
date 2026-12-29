"""Preserve physical source lines, lexer options and highlighter dispatch."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from sphinx.errors import ExtensionError
from sphinx.ext.viewcode import _html, _shared

if TYPE_CHECKING:
    from collections.abc import Iterator
    from unittest.mock import Mock

    from pygments.token import _TokenType

    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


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
