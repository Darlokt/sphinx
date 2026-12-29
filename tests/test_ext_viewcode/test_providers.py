"""Provider events, precedence and ownership of source snapshots."""

from __future__ import annotations

import os
import pickle
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal, get_type_hints

import pytest

from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _shared, _source

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


def test_source_info_annotations() -> None:
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    assert viewcode.SourceTag.__module__ == 'sphinx.ext.viewcode'
    annotations = get_type_hints(viewcode.SourceInfo)
    assert annotations['tags'] == Mapping[str, viewcode.SourceTag]
    assert annotations['filename'] == str | os.PathLike[str] | None


@pytest.mark.sphinx(
    'html',
    freshenv=True,
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_provider_snapshot_and_recovery(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: missing()\n   :module: virtual\n')
    tags: dict[str, viewcode.SourceTag] = {'other': ('def', 1, 1)}
    available = False
    calls: list[str] = []

    def source(_app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        calls.append(module)
        if available:
            return viewcode.SourceInfo('def missing(): pass\n', tags)
        return None

    app.connect('viewcode-find-source-info', source)
    app.build(force_all=True)
    assert calls == ['virtual']
    assert not viewcode.get_source_pages(app)

    available = True
    app.build()
    assert calls == ['virtual', 'virtual']
    assert not viewcode.get_source_pages(app)

    tags.clear()
    tags['missing'] = ('def', 1, 1)
    app.build()
    assert calls == ['virtual', 'virtual', 'virtual']
    assert viewcode.get_source_pages(app) == {'virtual': '_modules/virtual'}

    tags.clear()
    snapshot = _shared._state(app.env).sources['virtual']
    assert snapshot is not None
    assert snapshot.tags == {'missing': ('def', 1, 1)}
    _check_source_links(app)


@pytest.mark.parametrize('tag', [('def', True, 1), ('def', '1', 1), ('invalid', 1, 1)])
def test_viewcode_invalid_source_tags(tmp_path: Path, tag: viewcode.SourceTag) -> None:
    with pytest.raises(ExtensionError, match=r'Invalid viewcode source.*virtual'):
        _source._normalize(
            tmp_path, 'virtual', viewcode.SourceInfo('text\n', {'name': tag})
        )


@pytest.mark.parametrize('subclass', [False, True])
def test_viewcode_normalized_tags_are_owned_and_pickleable(
    tmp_path: Path, subclass: bool
) -> None:
    # Providers may attach unpickleable state to a tuple subclass.
    class ProviderTag(tuple[Literal['def'], int, int]):  # ruff: ignore[no-slots-in-tuple-subclass]
        callback: Callable[[], None]

    tag: viewcode.SourceTag = ('def', 1, 1)
    if subclass:
        provider_tag = ProviderTag(('def', 1, 1))
        provider_tag.callback = lambda: None
        tag = provider_tag
    tags = {'f': tag}
    snapshot = _source._normalize(
        tmp_path, 'virtual', viewcode.SourceInfo('def f(): pass\n', tags)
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

    info = viewcode.SourceInfo(
        Label('example'), {Label('demo'): ('other', 1, 1)}, lexer=Label('text')
    )
    snapshot = _source._normalize(tmp_path, 'demo', info)
    assert snapshot.code == 'example'
    assert snapshot.lexer == 'text'
    assert 'demo' in snapshot.tags
    assert pickle.loads(pickle.dumps(snapshot)) == snapshot


def test_viewcode_event_precedence(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: documented()\n   :module: facade\n')
    calls: list[str] = []

    def rich_location(
        _app: Sphinx, _module: str, _fullname: str
    ) -> viewcode.SourceLocation:
        calls.append('resolve')
        return viewcode.SourceLocation('virtual', 'implemented')

    def old_location(_app: Sphinx, _module: str, _fullname: str) -> str:
        pytest.fail('legacy resolution should not run after a rich result')

    def source(_app: Sphinx, _module: str) -> viewcode.SourceInfo:
        calls.append('source')
        return viewcode.SourceInfo(
            'def implemented(): pass\n',
            {'documented': ('def', 1, 1), 'implemented': ('def', 1, 1)},
        )

    def old_source(_app: Sphinx, _module: str) -> None:
        pytest.fail('legacy source event should not run after a rich result')

    app.connect('viewcode-resolve-source', rich_location)
    app.connect('viewcode-follow-imported', old_location)
    app.connect('viewcode-find-source-info', source)
    app.connect('viewcode-find-source', old_source)
    app.build(force_all=True)
    assert calls == ['resolve', 'source']
    assert 'virtual.html#implemented' in (app.outdir / 'zz-api.html').read_text()
    assert '#facade.documented' in (app.outdir / '_modules/virtual.html').read_text()
    _check_source_links(app)


def test_viewcode_invalid_location(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: name()\n   :module: facade\n')
    app.connect('viewcode-follow-imported', lambda *_: 1)
    with pytest.raises(ExtensionError, match='viewcode-follow-imported must return'):
        app.build()


def test_viewcode_legacy_events_keep_documented_names(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: Public.method()\n   :module: facade\n')
    app.connect('viewcode-follow-imported', lambda _app, _module, _fullname: 'virtual')
    app.connect(
        'viewcode-find-source',
        lambda _app, _module: (
            'def implementation(): pass\n',
            {'Public.method': ('def', 1, 1)},
        ),
    )
    app.build(force_all=True)
    assert 'virtual.html#Public.method' in (app.outdir / 'zz-api.html').read_text()
    _check_source_links(app)


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_provider_aliases(app: SphinxTestApp) -> None:
    (app.srcdir / 'facade.py').write_text(
        'from rewrite_example.core import helper as first, helper as second\n'
    )
    _write_api(
        app,
        '.. py:module:: facade\n\n.. py:function:: first()\n\n.. py:function:: second()\n',
    )
    tags: dict[str, viewcode.SourceTag] = {'first': ('def', 1, 1)}

    def source(_app: Sphinx, module: str) -> tuple[str, dict[str, viewcode.SourceTag]]:
        assert module == 'rewrite_example.core'
        return 'first = helper\ndef helper(): pass\n', tags

    app.connect('viewcode-find-source', source)
    app.build()
    api = app.outdir / 'zz-api.html'
    page = app.outdir / '_modules/rewrite_example/core.html'
    assert 'core.html#first"' in api.read_text()
    assert 'zz-api.html#facade.first"' in page.read_text()
    _check_source_links(app)

    tags['helper'] = ('def', 2, 2)
    app.build()
    assert 'core.html#first"' in api.read_text()
    assert 'core.html#helper"' in api.read_text()
    assert 'zz-api.html#facade.second"' in page.read_text()
    _check_source_links(app)

    del tags['first']
    app.build()
    assert api.read_text().count('core.html#helper"') == 2
    assert 'zz-api.html#facade.first"' in page.read_text()
    assert not app.warning.getvalue()
    _check_source_links(app)
