"""Virtual module paths, output collisions and reuse of retired destinations."""

from __future__ import annotations

import pytest

from sphinx.errors import ExtensionError
from sphinx.ext.viewcode import _shared

pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.parametrize(
    ('name', 'expected'),
    [('a', '_modules/a'), ('a.b', '_modules/a/b'), ('a.δ', '_modules/a/δ')],
)
def test_viewcode_logical_paths(name: str, expected: str) -> None:
    assert _shared._module_page(name) == expected
    assert '\\' not in _shared._module_page(name)


@pytest.mark.parametrize('name', ['', '.', '..', 'a..b', 'a/b', 'a\\b', 'a\x00b'])
def test_viewcode_invalid_logical_paths(name: str) -> None:
    assert _shared._module_page('valid.module') == '_modules/valid/module'
    with pytest.raises(ExtensionError, match='Invalid viewcode module name'):
        _shared._module_page(name)
