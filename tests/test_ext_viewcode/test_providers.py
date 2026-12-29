"""Provider events, precedence and ownership of source snapshots."""

from __future__ import annotations

import pickle
from typing import TYPE_CHECKING, Literal

import pytest

from sphinx.errors import ExtensionError
from sphinx.ext.viewcode import _source

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sphinx.ext.viewcode import _shared


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.parametrize('tag', [('def', True, 1), ('def', '1', 1), ('invalid', 1, 1)])
def test_viewcode_invalid_source_tags(tmp_path: Path, tag: _shared.SourceTag) -> None:
    with pytest.raises(ExtensionError, match=r'Invalid viewcode source.*virtual'):
        _source._normalize(
            tmp_path, 'virtual', _source.SourceInfo('text\n', {'name': tag})
        )


@pytest.mark.parametrize('subclass', [False, True])
def test_viewcode_normalized_tags_are_owned_and_pickleable(
    tmp_path: Path, subclass: bool
) -> None:
    # Providers may attach unpickleable state to a tuple subclass.
    class ProviderTag(tuple[Literal['def'], int, int]):  # ruff: ignore[no-slots-in-tuple-subclass]
        callback: Callable[[], None]

    tag: _shared.SourceTag = ('def', 1, 1)
    if subclass:
        provider_tag = ProviderTag(('def', 1, 1))
        provider_tag.callback = lambda: None
        tag = provider_tag
    tags = {'f': tag}
    snapshot = _source._normalize(
        tmp_path, 'virtual', _source.SourceInfo('def f(): pass\n', tags)
    )
    tags.clear()
    assert snapshot.tags == {'f': ('def', 1, 1)}
    assert type(snapshot.tags['f']) is tuple
    assert pickle.loads(pickle.dumps(snapshot)) == snapshot


def test_viewcode_provider_strings_are_pickleable(tmp_path: Path) -> None:
    class Label(str):  # ruff: ignore[subclass-builtin]
        __slots__ = ()

        def __str__(self) -> str:
            return 'formatted label'

    info = _source.SourceInfo(
        Label('example'), {Label('demo'): ('other', 1, 1)}, lexer=Label('text')
    )
    snapshot = _source._normalize(tmp_path, 'demo', info)
    assert snapshot.code == 'example'
    assert snapshot.lexer == 'text'
    assert 'demo' in snapshot.tags
    assert pickle.loads(pickle.dumps(snapshot)) == snapshot
