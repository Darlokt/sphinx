"""Resolve aliases, inherited members and repeated definitions in Python files."""

from __future__ import annotations

import importlib
import pickle
import sys
from dataclasses import replace
from functools import wraps
from typing import TYPE_CHECKING
from zipfile import ZipFile

import pytest

from sphinx import pycode
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _shared, _source
from sphinx.pycode import ModuleAnalyzer
from sphinx.pycode.parser import Parser
from sphinx.util.inspect import safe_getattr

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_named_object_source_links(app: SphinxTestApp) -> None:
    (app.srcdir / 'rewrite_example/identities.py').write_text(
        'class Token: pass\n'
        'Token = Token()\n\n'
        'class ClassWrapper(classmethod): pass\n\n'
        'class SpecialForm:\n'
        '    def __init__(self, function):\n'
        '        self.__module__ = function.__module__\n'
        '        self.__qualname__ = function.__qualname__\n\n'
        '@SpecialForm\n'
        'def form(): pass\n'
    )
    _write_api(
        app,
        '.. py:class:: ClassWrapper\n   :module: rewrite_example.identities\n\n'
        '.. py:data:: Token\n   :module: rewrite_example.identities\n\n'
        '.. py:function:: form()\n   :module: rewrite_example.identities\n',
    )
    app.build(force_all=True)
    assert not app.warning.getvalue()
    body = (app.outdir / 'zz-api.html').read_text()
    for name in ('ClassWrapper', 'Token', 'form'):
        assert f'identities.html#{name}' in body
    _check_source_links(app)


def test_viewcode_mock_call(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_api(
        app, '.. py:function:: call(*args, **kwargs)\n   :module: unittest.mock\n'
    )
    lookups: list[object] = []
    original = safe_getattr

    def guarded_getattr(value: object, name: str) -> Any:
        if name == '__wrapped__':
            lookups.append(value)
            if len(lookups) > 8:
                pytest.fail('unbounded mock wrapper lookup')
        return original(value, name)

    monkeypatch.setattr(_source, 'safe_getattr', guarded_getattr)
    app.build(force_all=True)
    assert lookups == []
    assert not app.warning.getvalue()
    assert 'viewcode-link' not in (app.outdir / 'zz-api.html').read_text()
    assert not viewcode.get_source_pages(app)


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_refreshes_old_matrix_index(
    app: SphinxTestApp,
    make_app: Callable[..., SphinxTestApp],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code = (
        'def first(a, b):\n    return (\n        a\n        @ b\n    )\n\n'
        'def second():\n    return 42\n'
    )
    filename = app.srcdir / 'rewrite_example/matrix.py'
    filename.write_text(code)
    _write_api(
        app, '.. py:function:: first(a, b)\n   :module: rewrite_example.matrix\n'
    )
    app.build(force_all=True)
    state = _shared._state(app.env)
    snapshot = state.sources['rewrite_example.matrix']
    assert snapshot is not None
    assert snapshot.definitions is not None
    old = replace(
        snapshot.definitions.copy(),
        version=(1, sys.implementation.name, sys.version_info[:2]),
    )
    old.occurrences['second'] = (('def', 4, 8),)
    state.sources['rewrite_example.matrix'] = replace(
        snapshot,
        tags={**snapshot.tags, 'second': ('def', 4, 8)},
        definitions=old,
    )
    (app.doctreedir / 'environment.pickle').write_bytes(pickle.dumps(app.env))
    app.cleanup()
    restored = make_app('html', srcdir=app.srcdir, builddir=app.doctreedir.parent)
    restored.build()
    refreshed = _shared._state(restored.env).sources['rewrite_example.matrix']
    assert refreshed is not None
    assert refreshed.definitions is not None
    assert refreshed.definitions.find('second') == ('def', 7, 8)
    assert refreshed.definitions.version == pycode._DEFINITION_INDEX_VERSION

    def unexpected_parse(_parser: Parser) -> None:
        pytest.fail('unchanged corrected index was reparsed')

    monkeypatch.setattr(Parser, 'parse', unexpected_parse)
    restored.build()
    _check_source_links(restored)


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_reuses_analysis(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_api(app, '.. autoattribute:: rewrite_example.Widget.value\n')
    app.build(force_all=True)
    parsed: list[str] = []
    acquired: list[str] = []
    parse = Parser.parse
    get_source = ModuleAnalyzer.get_module_source

    @wraps(parse)
    def record_parse(self: Parser) -> None:
        parsed.append(self.code)
        parse(self)

    @wraps(get_source)
    def record_source(module: str) -> Any:
        acquired.append(module)
        return get_source(module)

    monkeypatch.setattr(Parser, 'parse', record_parse)
    monkeypatch.setattr(ModuleAnalyzer, 'get_module_source', record_source)
    app.build()
    assert 'rewrite_example.core' in acquired
    assert parsed == []
    _check_source_links(app)


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_repeated_definitions(app: SphinxTestApp) -> None:
    (app.srcdir / 'repeated.py').write_text(
        'class Example:\n'
        '    if True:\n'
        '        @property\n'
        '        def value(self): return 1\n'
        '    else:\n'
        '        @property\n'
        '        def value(self): return 2\n'
        'Original = Example\n'
        'class Example: pass\n',
        encoding='utf8',
    )
    _write_api(
        app,
        '.. py:module:: repeated\n\n'
        '.. py:class:: Original\n\n'
        '   .. py:property:: value\n\n'
        '.. py:class:: Example\n',
    )
    app.build(force_all=True)
    assert not app.warning.getvalue()
    api = (app.outdir / 'zz-api.html').read_text()
    assert 'repeated.html#Example-L1"' in api
    assert 'repeated.html#Example.value-L3"' in api
    assert 'repeated.html#Example"' in api
    source = (app.outdir / '_modules/repeated.html').read_text()
    assert 'zz-api.html#repeated.Original"' in source
    assert 'zz-api.html#repeated.Original.value"' in source
    assert 'zz-api.html#repeated.Example"' in source
    _check_source_links(app)

    # A missing line leaves both class definitions plausible.
    original = sys.modules['repeated'].Original
    del original.__firstlineno__
    app.build()
    assert not app.warning.getvalue()
    api = (app.outdir / 'zz-api.html').read_text()
    assert api.count('repeated.html#Example"') == 1
    assert 'repeated.html#Example-L1"' not in api
    assert 'repeated.html#Example.value-L3"' in api
    _check_source_links(app)


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_aliases_accessors_and_wrappers(app: SphinxTestApp) -> None:
    _write_api(
        app,
        """.. autodata:: rewrite_example.picks.morning

.. autoclass:: rewrite_example.api.PublicWidget

.. autofunction:: rewrite_example.core.helper

.. autofunction:: rewrite_example.api.renamed_helper

.. autoattribute:: rewrite_example.api.PublicWidget.value

.. autoattribute:: rewrite_example.api.PublicWidget.cached

.. automethod:: rewrite_example.api.Child.static

.. automethod:: rewrite_example.api.Child.class_method

.. autofunction:: rewrite_example.core.decorated
""",
    )
    app.build(force_all=True)
    assert not app.warning.getvalue()
    result = (app.outdir / 'zz-api.html').read_text()
    assert '_modules/rewrite_example/core.html#Widget.value-L' in result
    assert '_modules/rewrite_example/core.html#Widget.cached' in result
    assert '_modules/rewrite_example/core.html#Widget.static' in result
    assert '_modules/rewrite_example/core.html#Widget.class_method' in result
    assert '_modules/rewrite_example/core.html#decorated' in result
    source = (app.outdir / '_modules/rewrite_example/core.html').read_text()
    assert '#rewrite_example.api.PublicWidget' in source
    assert '#rewrite_example.api.renamed_helper' in source
    assert '#rewrite_example.picks.Widget' not in source
    _check_source_links(app)


def test_viewcode_caches_source_without_filename(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def unavailable(module: str) -> tuple[None, None]:
        calls.append(module)
        return None, None

    monkeypatch.setattr(ModuleAnalyzer, 'get_module_source', unavailable)
    assert _source._acquire(app, 'virtual') is None
    assert _source._acquire(app, 'virtual') is None
    assert calls == ['virtual']


@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_zip_dependency(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = app.srcdir / 'source.zip'
    with ZipFile(archive, 'w') as package:
        package.writestr('viewcode_zipped.py', 'def f(): pass\n')
    monkeypatch.syspath_prepend(str(archive))
    _write_api(app, '.. py:function:: f()\n   :module: viewcode_zipped\n')
    app.build()
    assert archive in app.env.dependencies['zz-api']
    assert archive / 'viewcode_zipped.py' not in app.env.dependencies['zz-api']
    reads: list[str] = []
    app.connect('source-read', lambda _app, docname, _source: reads.append(docname))
    app.build()
    assert reads == []
    with ZipFile(archive, 'w') as package:
        package.writestr('viewcode_zipped.py', 'def f(): return 42\n')
    importlib.invalidate_caches()
    app.build()
    assert reads == ['zz-api']
    assert '42' in (app.outdir / '_modules/viewcode_zipped.html').read_text()
