"""Test sphinx.ext.viewcode extension."""

from __future__ import annotations

import importlib
import os
import pickle
import re
import shutil
import subprocess
import sys
from copy import copy
from dataclasses import replace
from functools import lru_cache, partial, wraps
from html.parser import HTMLParser
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING, Literal, cast
from unittest.mock import Mock
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile

import pygments
import pytest
from docutils import nodes

from sphinx import addnodes, highlighting, pycode
from sphinx._cli.util.errors import strip_escape_sequences
from sphinx.builders.dummy import DummyBuilder
from sphinx.builders.epub3 import Epub3Builder
from sphinx.builders.html import StandaloneHTMLBuilder
from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.pycode import ModuleAnalyzer
from sphinx.pycode.parser import Parser
from sphinx.util import logging
from sphinx.util.inspect import safe_getattr
from sphinx.util.parallel import parallel_available

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Any

    from docutils.nodes import Node
    from pygments.token import _TokenType

    from sphinx.application import Sphinx
    from sphinx.environment import BuildEnvironment
    from sphinx.testing.util import SphinxTestApp


def check_viewcode_output(app: SphinxTestApp) -> str:
    if tuple(map(int, pygments.__version__.split('.')[:2])) >= (2, 21):
        ds = '"""this is Class1"""'
    else:
        ds = '&quot;&quot;&quot;this is Class1&quot;&quot;&quot;'

    warnings = re.sub(r'\\+', '/', app.warning.getvalue())
    assert re.findall(
        r"index.rst:\d+: WARNING: Object named 'func1' not found in include "
        r"file .*/spam/__init__.py'",
        warnings,
    )

    result = (app.outdir / 'index.html').read_text(encoding='utf8')
    assert result.count('href="_modules/spam/mod1.html#func1"') == 2
    assert result.count('href="_modules/spam/mod2.html#func2"') == 2
    assert result.count('href="_modules/spam/mod1.html#Class1"') == 2
    assert result.count('href="_modules/spam/mod2.html#Class2"') == 2
    assert result.count('@decorator') == 1

    # test that the class attribute is correctly documented
    assert result.count('this is Class3') == 2
    assert 'this is the class attribute class_attr' in result
    # the next assert fails, until the autodoc bug gets fixed
    assert result.count('this is the class attribute class_attr') == 2

    result = (app.outdir / '_modules/spam/mod1.html').read_text(encoding='utf8')
    # filter pygments classes
    result = re.sub('<span class="[^"]{,2}">', '<span>', result)
    assert (
        '<div class="viewcode-block" id="Class1">\n'
        '<a class="viewcode-back" href="../../index.html#spam.Class1">[docs]</a>\n'
    ) in result
    assert '<span>@decorator</span>\n' in result
    assert (
        '<span>class</span><span> </span><span>Class1</span><span>:</span>\n' in result
    )
    assert f'<span>    </span><span>{ds}</span></div>\n' in result

    return result


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode',
    freshenv=True,
    confoverrides={'viewcode_line_numbers': True},
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_linenos(app: SphinxTestApp) -> None:
    shutil.rmtree(app.outdir / '_modules', ignore_errors=True)
    app.build(force_all=True)

    result = check_viewcode_output(app)
    assert '<span class="linenos"> 1</span>' in result


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode',
    freshenv=True,
    confoverrides={'viewcode_line_numbers': False},
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode(app: SphinxTestApp) -> None:
    shutil.rmtree(app.outdir / '_modules', ignore_errors=True)
    app.build(force_all=True)

    result = check_viewcode_output(app)
    assert 'class="linenos">' not in result


@pytest.mark.sphinx('epub', testroot='ext-viewcode')
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_epub_default(app: SphinxTestApp) -> None:
    shutil.rmtree(app.outdir)
    app.build(force_all=True)

    assert not (app.outdir / '_modules/spam/mod1.xhtml').exists()

    result = (app.outdir / 'index.xhtml').read_text(encoding='utf8')
    assert result.count('href="_modules/spam/mod1.xhtml#func1"') == 0


@pytest.mark.sphinx(
    'epub',
    testroot='ext-viewcode',
    confoverrides={'viewcode_enable_epub': True},
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_epub_enabled(app: SphinxTestApp) -> None:
    app.build(force_all=True)

    assert (app.outdir / '_modules/spam/mod1.xhtml').exists()

    result = (app.outdir / 'index.xhtml').read_text(encoding='utf8')
    assert result.count('href="_modules/spam/mod1.xhtml#func1"') == 2


@pytest.mark.sphinx('html', testroot='ext-viewcode', tags=['test_linkcode'])
@pytest.mark.usefixtures('rollback_sysmodules')
def test_linkcode(app: SphinxTestApp) -> None:
    app.build(filenames=[app.srcdir / 'objects.rst'])

    stuff = (app.outdir / 'objects.html').read_text(encoding='utf8')

    assert 'https://foobar/source/foolib.py' in stuff
    assert 'https://foobar/js/' in stuff
    assert 'https://foobar/c/' in stuff
    assert 'https://foobar/cpp/' in stuff
    assert 'http://foobar/rst/' in stuff


@pytest.mark.sphinx('html', testroot='ext-viewcode-find', freshenv=True)
def test_local_source_files(app: SphinxTestApp) -> None:
    def find_source(
        app: Sphinx, modname: str
    ) -> tuple[str, dict[str, tuple[str, int, int]]]:
        if modname == 'not_a_package':
            source = app.srcdir / 'not_a_package/__init__.py'
            tags = {
                'func1': ('def', 1, 1),
                'Class1': ('class', 1, 1),
                'not_a_package.submodule.func1': ('def', 1, 1),
                'not_a_package.submodule.Class1': ('class', 1, 1),
            }
        else:
            source = app.srcdir / 'not_a_package/submodule.py'
            tags = {
                'not_a_package.submodule.func1': ('def', 11, 15),
                'Class1': ('class', 19, 22),
                'not_a_package.submodule.Class1': ('class', 19, 22),
                'Class3': ('class', 25, 30),
                'not_a_package.submodule.Class3.class_attr': ('other', 29, 29),
            }
        return source.read_text(encoding='utf8'), tags

    app.connect('viewcode-find-source', find_source)
    app.build(force_all=True)

    warnings = re.sub(r'\\+', '/', app.warning.getvalue())
    assert re.findall(
        r"index.rst:\d+: WARNING: Object named 'func1' not found in include "
        r"file .*/not_a_package/__init__.py'",
        warnings,
    )

    result = (app.outdir / 'index.html').read_text(encoding='utf8')
    for needle in (
        'href="_modules/not_a_package.html#func1"',
        'href="_modules/not_a_package.html#not_a_package.submodule.func1"',
        'href="_modules/not_a_package/submodule.html#Class1"',
        'href="_modules/not_a_package/submodule.html#Class3"',
        'href="_modules/not_a_package/submodule.html#not_a_package.submodule.Class1"',
        'href="_modules/not_a_package/submodule.html#not_a_package.submodule.Class3.class_attr"',
        'This is the class attribute class_attr',
    ):
        assert result.count(needle) == 1


@pytest.mark.sphinx('html', testroot='ext-viewcode-find-package', freshenv=True)
def test_find_local_package_import_path(app: Sphinx) -> None:
    app.build(force_all=True)
    result = (app.outdir / 'index.html').read_text(encoding='utf8')

    count_func1 = result.count(
        'href="_modules/main_package/subpackage/_subpackage2/submodule.html#func1"'
    )
    assert count_func1 == 1

    count_class1 = result.count(
        'href="_modules/main_package/subpackage/_subpackage2/submodule.html#Class1"'
    )
    assert count_class1 == 1

    count_class3 = result.count(
        'href="_modules/main_package/subpackage/_subpackage2/submodule.html#Class3"'
    )
    assert count_class3 == 1


@pytest.mark.parametrize(
    'parallel',
    [
        pytest.param(1, marks=pytest.mark.sphinx(parallel=1)),
        pytest.param(
            2,
            marks=[
                pytest.mark.sphinx(parallel=2),
                pytest.mark.skipif(
                    not parallel_available,
                    reason='parallel readers require multiprocessing on POSIX',
                ),
            ],
        ),
    ],
)
@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_unused_source_module',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_unused_source_module(app: SphinxTestApp, parallel: int) -> None:
    assert app.parallel == parallel
    app.build(force_all=True)
    assert not app.warning.getvalue()
    assert 'viewcode-link' not in (app.outdir / 'zz-api.html').read_text()
    assert not (app.outdir / '_modules/index.html').exists()
    assert not (app.outdir / '_modules/rewrite_example/_types.html').exists()
    if parallel == 2:
        status = strip_escape_sequences(app.status.getvalue())
        assert re.search(r'reading sources\.\.\. \[\s*\d+%\] \S+ \.\. \S+', status)


class _ViewcodeHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.links: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if node_id := attributes.get('id'):
            self.ids.add(node_id)
        if tag == 'a' and (href := attributes.get('href')):
            self.links.append((href, attributes.get('class') or ''))


def _check_source_links(app: SphinxTestApp) -> None:
    pages: dict[Path, _ViewcodeHTML] = {}
    for path in app.outdir.rglob('*'):
        if path.suffix not in {'.html', '.xhtml', '.htm'}:
            continue
        parser = _ViewcodeHTML()
        parser.feed(path.read_text(encoding='utf8'))
        pages[path.resolve()] = parser
    for output_path, page in pages.items():
        for href, classes in page.links:
            if (
                'viewcode-back' not in classes
                and '_modules/' not in href
                and '_modules' not in output_path.parts
            ):
                continue
            uri = urlsplit(href)
            if uri.scheme or uri.netloc:
                continue
            target = (
                (output_path.parent / unquote(uri.path)).resolve()
                if uri.path
                else output_path
            )
            if target.is_dir():
                target /= 'index.html'
            if target.suffix not in {'.html', '.xhtml', '.htm'}:
                continue
            assert target in pages, (output_path, href)
            if uri.fragment:
                assert unquote(uri.fragment) in pages[target].ids, (output_path, href)


def _api(app: SphinxTestApp, body: str) -> None:
    (app.srcdir / 'zz-api.rst').write_text('API\n===\n\n' + body, encoding='utf8')


@pytest.mark.sphinx('dummy', testroot='ext-viewcode-rewrite', srcdir='viewcode-preview')
def test_viewcode_html_format_without_output_paths(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A builder can consume HTML without writing standalone files.
    monkeypatch.setattr(DummyBuilder, 'format', 'html')
    _api(app, 'No requests.\n')
    app.build()
    assert not viewcode.get_source_pages(app)
    _api(app, '.. py:function:: f()\n   :module: preview\n')
    app.connect('viewcode-follow-imported', lambda *_: 'preview')
    app.connect(
        'viewcode-find-source', lambda *_: ('def f(): pass', {'f': ('def', 1, 1)})
    )
    app.build()
    assert viewcode.get_source_pages(app) == {'preview': '_modules/preview'}
    assert not app.warning.getvalue()


def test_viewcode_fabricated_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups: list[str] = []

    class Fabricated:
        def __init__(self, parent: object = None) -> None:
            self.parent = parent

        def __getattr__(self, name: str) -> object:
            if name != '__wrapped__':
                raise AttributeError(name)
            lookups.append(name)
            if len(lookups) > 8:
                pytest.fail('unbounded wrapper lookup')
            return Fabricated(self)

    module = ModuleType('fabricated_wrapper')
    module.__dict__['value'] = Fabricated()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    viewcode._runtime_location(module.__name__, 'value', {})
    assert lookups == []


def test_viewcode_wrapper_descriptor(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []

    def original() -> None:
        pass

    class Wrapper:
        def get_wrapped(self) -> Callable[[], None]:
            calls.append(self)
            return original

        __wrapped__ = property(get_wrapped)

    module = ModuleType('descriptor_wrapper')
    module.__dict__['value'] = Wrapper()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    result = viewcode._runtime_location(module.__name__, 'value', {})
    assert result is not None
    assert (result.module, result.fullname) == (
        original.__module__,
        original.__qualname__,
    )
    assert calls == [module.__dict__['value']]


def test_viewcode_fresh_wrapper_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(sys, 'getrecursionlimit', lambda: 8)

    class Wrapper:
        def __init__(self, parent: object = None) -> None:
            self.parent = parent

        def get_wrapped(self) -> Wrapper:
            calls.append(self)
            if len(calls) > 10:
                pytest.fail('unbounded wrapper chain')
            return Wrapper(self)

        __wrapped__ = property(get_wrapped)

    module = ModuleType('fresh_wrapper')
    module.__dict__['value'] = Wrapper()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert viewcode._runtime_location(module.__name__, 'value', {}) is None
    assert len(calls) <= 8


@pytest.mark.parametrize('kind', ['mixed', 'cached', 'static', 'class', 'cycle'])
def test_viewcode_runtime_wrappers(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    def original(_cls: type[object] = object) -> None:
        pass

    @wraps(original)
    def wrapped() -> None:
        pass

    value: object
    if kind == 'mixed':
        wrapped.__dict__['__wrapped__'] = partial(original)
        value = partial(wrapped)
    elif kind == 'cached':
        value = lru_cache()(original)
    elif kind == 'static':
        value = staticmethod(original)
    elif kind == 'class':
        value = classmethod(original)
    else:
        wrapped.__dict__['__wrapped__'] = wrapped
        value = wrapped
    module = ModuleType('runtime_wrapper')
    module.__dict__['value'] = value
    monkeypatch.setitem(sys.modules, module.__name__, module)
    result = viewcode._runtime_location(module.__name__, 'value', {})
    if kind == 'cycle':
        assert result is None
    else:
        assert result is not None
        assert result.fullname == original.__qualname__


@pytest.mark.parametrize('base', [classmethod, staticmethod])
def test_viewcode_wrapper_classes(
    monkeypatch: pytest.MonkeyPatch, base: type[object]
) -> None:
    module = ModuleType('wrapper_class')
    module.__dict__['Wrapper'] = type(
        'Wrapper', (base,), {'__module__': module.__name__}
    )
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert viewcode._runtime_location(module.__name__, 'Wrapper', {}) == (
        viewcode._Resolved(module.__name__, 'Wrapper', kind='class')
    )


@pytest.mark.parametrize('fullname', [None, 'implemented'])
def test_viewcode_named_runtime_objects(
    monkeypatch: pytest.MonkeyPatch, fullname: str | None
) -> None:
    module = ModuleType('named_object')
    value = SimpleNamespace(__module__=module.__name__)
    if fullname is not None:
        value.__qualname__ = fullname
    module.__dict__['documented'] = value
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert viewcode._runtime_location(module.__name__, 'documented', {}) == (
        viewcode._Resolved(
            module.__name__,
            fullname or 'documented',
            provider_alias='documented' if fullname else None,
        )
    )


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-named-objects'
)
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
    _api(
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


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-mock-call'
)
def test_viewcode_mock_call(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _api(app, '.. py:function:: call(*args, **kwargs)\n   :module: unittest.mock\n')
    lookups: list[object] = []
    original = safe_getattr

    def guarded_getattr(value: object, name: str) -> Any:
        if name == '__wrapped__':
            lookups.append(value)
            if len(lookups) > 8:
                pytest.fail('unbounded mock wrapper lookup')
        return original(value, name)

    monkeypatch.setattr(viewcode, 'safe_getattr', guarded_getattr)
    app.build(force_all=True)
    assert lookups == []
    assert not app.warning.getvalue()
    assert 'viewcode-link' not in (app.outdir / 'zz-api.html').read_text()
    assert not viewcode.get_source_pages(app)


@pytest.mark.parametrize('parallel', [1, 2])
@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    confoverrides={'viewcode_follow_imported_members': False, 'html_theme': 'basic'},
    srcdir='viewcode-unused-provider-ranges',
)
def test_viewcode_unused_provider_ranges(
    app: SphinxTestApp,
    make_app: Callable[..., SphinxTestApp],
    parallel: int,
    legacy: bool,
) -> None:
    if parallel == 2 and not parallel_available:
        pytest.skip('requires parallel readers')
    app.parallel = parallel
    _api(app, '.. py:function:: used()\n   :module: virtual\n')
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
    snapshot = viewcode._state(app.env).sources['virtual']
    assert snapshot is not None
    assert snapshot.tags == tags
    _check_source_links(app)
    if parallel == 2:
        status = strip_escape_sequences(app.status.getvalue())
        assert re.search(r'reading sources\.\.\. \[\s*\d+%\] \S+ \.\. \S+', status)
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


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    confoverrides={'viewcode_follow_imported_members': False},
    srcdir='viewcode-early-range-error',
)
@pytest.mark.parametrize('outside', [False, True])
def test_viewcode_range_errors_precede_output(
    app: SphinxTestApp, outside: bool
) -> None:
    _api(
        app,
        '.. py:function:: first()\n   :module: virtual\n\n'
        '.. py:function:: second()\n   :module: virtual\n',
    )

    def source(_app: Sphinx, _module: str) -> viewcode.SourceInfo:
        return viewcode.SourceInfo(
            'line\n' * 4,
            {
                'first': ('def', 10 if outside else 1, 12 if outside else 3),
                'second': ('def', 2, 4),
            },
            lexer='none',
        )

    app.connect('viewcode-find-source-info', source)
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
@pytest.mark.parametrize('outside', [False, True])
@pytest.mark.sphinx(
    testroot='ext-viewcode-rewrite',
    confoverrides={'viewcode_follow_imported_members': False},
    srcdir='viewcode-unused-builder-ranges',
)
def test_viewcode_unsupported_builder_ranges(
    app: SphinxTestApp, builder: str, outside: bool
) -> None:
    assert app.builder.name == builder
    _api(
        app,
        '.. py:function:: first()\n   :module: virtual\n\n'
        '.. py:function:: second()\n   :module: virtual\n',
    )

    def source(_app: Sphinx, _module: str) -> viewcode.SourceInfo:
        return viewcode.SourceInfo(
            'line\n' * 4,
            {
                'first': ('def', 10 if outside else 1, 12 if outside else 3),
                'second': ('def', 2, 4),
            },
        )

    app.connect('viewcode-find-source-info', source)
    app.build(force_all=True)
    assert viewcode.get_source_pages(app) == {}
    assert not (app.outdir / '_modules').exists()


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-old-matrix-index'
)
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
    _api(app, '.. py:function:: first(a, b)\n   :module: rewrite_example.matrix\n')
    app.build(force_all=True)
    state = viewcode._state(app.env)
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
    refreshed = viewcode._state(restored.env).sources['rewrite_example.matrix']
    assert refreshed is not None
    assert refreshed.definitions is not None
    assert refreshed.definitions.find('second') == ('def', 7, 8)
    assert refreshed.definitions.version == pycode._DEFINITION_INDEX_VERSION

    def unexpected_parse(_parser: Parser) -> None:
        pytest.fail('unchanged corrected index was reparsed')

    monkeypatch.setattr(Parser, 'parse', unexpected_parse)
    restored.build()
    _check_source_links(restored)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_reuses_analysis',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_reuses_analysis(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _api(app, '.. autoattribute:: rewrite_example.Widget.value\n')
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


@pytest.fixture
def highlight_spy(monkeypatch: pytest.MonkeyPatch) -> Mock:
    # Observe the engine without replacing the bridge methods under test.
    spy = Mock(wraps=pygments.highlight)
    monkeypatch.setattr(highlighting, 'highlight', spy)
    return spy


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_highlight_cache',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_highlight_cache(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch, highlight_spy: Mock
) -> None:
    _api(app, '.. autofunction:: rewrite_example.core.helper\n')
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
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_cache_inputs',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_cache_inputs(app: SphinxTestApp, highlight_spy: Mock) -> None:
    _api(app, '.. py:function:: thing()\n   :module: virtual\n')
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


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_cache_warning',
    confoverrides={
        'viewcode_follow_imported_members': False,
        'suppress_warnings': ['misc.highlighting_failure'],
    },
)
def test_viewcode_cache_preserves_warnings(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: thing()\n   :module: virtual\n')

    def source(_app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        if module == 'virtual':
            return viewcode.SourceInfo(
                'reST ``like`` text\n', {'thing': ('def', 1, 1)}, lexer='python'
            )
        return None

    app.connect('viewcode-find-source-info', source)
    app.build(force_all=True)
    assert not app.warning.getvalue()
    assert not list((app.doctreedir / 'viewcode' / 'highlight-v1').glob('*.json'))
    app.config.suppress_warnings = []
    app.build()
    assert (
        'highlighting_failure' in app.warning.getvalue()
        or 'Retrying in relaxed mode' in app.warning.getvalue()
    )
    assert not list((app.doctreedir / 'viewcode' / 'highlight-v1').glob('*.json'))


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_cache_io',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_cache_io_failure(app: SphinxTestApp) -> None:
    _api(app, '.. autofunction:: rewrite_example.core.helper\n')
    (app.doctreedir / 'viewcode').write_text('not a directory')
    app.build(force_all=True)
    app.build()
    assert not app.warning.getvalue()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_cache_hooks',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_cache_runs_page_hooks(app: SphinxTestApp) -> None:
    _api(app, '.. autofunction:: rewrite_example.core.helper\n')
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
    run = viewcode._run(app)
    run.highlight_keys.clear()
    viewcode.build_finished(app, RuntimeError())
    assert artifact.exists()
    run.collected = False
    viewcode.build_finished(app, None)
    assert artifact.exists()
    app.build()
    assert len(seen) == 2
    assert (
        'Invocation 2'
        in (app.outdir / '_modules/rewrite_example/core.html').read_text()
    )
    _api(app, 'No requests.\n')
    app.build()
    assert not list(foreign.parent.glob('*.json'))
    assert foreign.read_text() == 'preserve'


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-cache-unicode'
)
def test_viewcode_highlight_cache_unicode(app: SphinxTestApp) -> None:
    snapshot = viewcode._Snapshot('text\ud800\n', {}, None, 'none')
    first = viewcode._highlight_source(app, snapshot)
    second = viewcode._highlight_source(app, snapshot)
    assert first == second
    assert 'text\ud800' in first


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    parallel=2,
    srcdir='viewcode-warm-cache-conflict',
    confoverrides={'viewcode_follow_imported_members': False},
)
@pytest.mark.skipif(not parallel_available, reason='requires POSIX parallel readers')
def test_viewcode_warm_cache_preserves_conflicts(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: thing()\n   :module: virtual\n')
    (app.srcdir / 'filler-1.rst').write_text(
        'Other\n=====\n\n.. py:function:: other()\n   :module: virtual\n'
    )
    changed = False

    def source(_app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        if module == 'virtual':
            line = 2 if changed and app.env.docname == 'filler-1' else 1
            return viewcode.SourceInfo(
                'def first(): pass\ndef second(): pass\n',
                {'thing': ('def', line, line), 'other': ('def', 2, 2)},
            )
        return None

    app.connect('viewcode-find-source-info', source)
    app.build(force_all=True)
    assert list((app.doctreedir / 'viewcode' / 'highlight-v1').glob('*.json'))
    changed = True
    for docname in ('zz-api', 'filler-1'):
        path = app.srcdir / f'{docname}.rst'
        path.write_text(path.read_text() + '\nChanged.\n')
    with pytest.raises(ExtensionError, match='Conflicting viewcode source snapshots'):
        app.build(force_all=True)


@pytest.mark.parametrize(
    ('name', 'expected'),
    [('a', '_modules/a'), ('a.b', '_modules/a/b'), ('a.δ', '_modules/a/δ')],
)
def test_viewcode_logical_paths(name: str, expected: str) -> None:
    assert viewcode._module_page(name) == expected
    assert '\\' not in viewcode._module_page(name)


@pytest.mark.parametrize('name', ['', '.', '..', 'a..b', 'a/b', 'a\\b', 'a\x00b'])
def test_viewcode_invalid_logical_paths(name: str) -> None:
    assert viewcode._module_page('valid.module') == '_modules/valid/module'
    with pytest.raises(ExtensionError, match='Invalid viewcode module name'):
        viewcode._module_page(name)


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-repeated-definitions'
)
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
    _api(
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


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_aliases_accessors_and_wrappers',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_aliases_accessors_and_wrappers(app: SphinxTestApp) -> None:
    _api(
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


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_incremental_requests',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_incremental_requests(app: SphinxTestApp) -> None:
    _api(app, '.. autoclass:: rewrite_example.Widget\n')
    app.build(force_all=True)
    module = app.outdir / '_modules/rewrite_example/core.html'
    assert module.is_file()
    assert not (app.outdir / '.sphinx-viewcode.json').exists()
    foreign = app.outdir / '_modules/foreign.html'
    foreign.write_text('owned by another extension')
    _api(
        app,
        '.. autoclass:: rewrite_example.Widget\n\n.. autofunction:: rewrite_example.core.helper\n',
    )
    app.build()
    assert 'id="helper"' in module.read_text()
    _check_source_links(app)
    _api(app, 'No source requests.\n')
    app.build()
    assert not viewcode.get_source_pages(app)
    assert 'viewcode-link' not in (app.outdir / 'zz-api.html').read_text()
    assert module.exists()
    assert foreign.read_text() == 'owned by another extension'


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_no_index_and_line_number_update',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_no_index_and_line_number_update(app: SphinxTestApp) -> None:
    _api(app, '.. autoclass:: rewrite_example.Widget\n   :no-index:\n')
    app.build(force_all=True)
    module = app.outdir / '_modules/rewrite_example/core.html'
    assert 'viewcode-back' not in module.read_text()
    assert 'core.html#Widget' in (app.outdir / 'zz-api.html').read_text()
    app.config.viewcode_line_numbers = True
    app.build(force_all=True)
    assert 'class="linenos"' in module.read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_multiple_owners',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_multiple_owners(app: SphinxTestApp) -> None:
    assert isinstance(app.builder, StandaloneHTMLBuilder)
    # Isolate source ownership from search's stale entries on document deletion.
    app.builder.search = False
    _api(app, '.. autoclass:: rewrite_example.core.Widget\n')
    (app.srcdir / 'a-public.rst').write_text(
        'Public\n======\n\n.. autoclass:: rewrite_example.Widget\n'
    )
    index = app.srcdir / 'index.rst'
    index.write_text(index.read_text() + '\n   a-public\n')
    app.build(force_all=True)
    module = app.outdir / '_modules/rewrite_example/core.html'
    assert '../../a-public.html#rewrite_example.Widget' in module.read_text()
    (app.srcdir / 'a-public.rst').unlink()
    index.write_text(index.read_text().replace('   a-public\n', ''))
    app.build()
    assert '../../zz-api.html#rewrite_example.core.Widget' in module.read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_whole_module_provider',
)
def test_viewcode_whole_module_provider(app: SphinxTestApp) -> None:
    _api(app, 'An example file.\n')
    filename = app.srcdir / 'example.txt'
    filename.write_text('A non-Python language.\n')
    calls: list[str] = []

    def source(_app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        calls.append(module)
        if module == 'virtual':
            return viewcode.SourceInfo(
                filename.read_text(),
                {'unused': ('def', 100, 110), 'builtin': ('def', 0, 0)},
                filename,
                'none',
            )
        return None

    def link(app: Sphinx, doctree: Node) -> None:
        if app.env.docname == 'zz-api':
            paragraph = nodes.paragraph()
            paragraph += viewcode.make_source_link(app, 'virtual')
            assert isinstance(doctree, nodes.document)
            doctree += paragraph

    app.connect('viewcode-find-source-info', source)
    app.connect('doctree-read', link)
    with pytest.raises(ExtensionError, match='not been finalized'):
        viewcode.get_source_pages(app)
    app.build(force_all=True)
    assert calls == ['virtual']
    assert viewcode.get_source_pages(app) == {'virtual': '_modules/virtual'}
    assert filename in app.env.dependencies['zz-api']
    assert 'viewcode-back' not in (app.outdir / '_modules/virtual.html').read_text()
    _check_source_links(app)
    app.build()
    assert calls == ['virtual', 'virtual']


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    confoverrides={'viewcode_follow_imported_members': False},
    srcdir='test_viewcode_provider_snapshot_and_recovery',
)
def test_viewcode_provider_snapshot_and_recovery(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: missing()\n   :module: virtual\n')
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
    snapshot = viewcode._state(app.env).sources['virtual']
    assert snapshot is not None
    assert snapshot.tags == {'missing': ('def', 1, 1)}
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    confoverrides={'viewcode_follow_imported_members': False},
    parallel=2,
    srcdir='test_viewcode_parallel_snapshots',
)
@pytest.mark.skipif(
    not parallel_available, reason='parallel readers require multiprocessing on POSIX'
)
@pytest.mark.parametrize('conflict', [False, True])
def test_viewcode_parallel_snapshots(app: SphinxTestApp, conflict: bool) -> None:
    _api(app, '.. py:function:: second()\n   :module: virtual\n')
    (app.srcdir / 'filler-1.rst').write_text(
        'First\n=====\n\n.. py:function:: first()\n   :module: virtual\n'
    )

    def source(app: Sphinx, module: str) -> viewcode.SourceInfo | None:
        if app.env.docname == 'filler-1' and not conflict:
            return None
        code = 'def first(): pass\ndef second(): pass\n'
        if app.env.docname == 'filler-1':
            code += '# conflicting worker\n'
        return viewcode.SourceInfo(
            code, {'first': ('def', 1, 1), 'second': ('def', 2, 2)}
        )

    app.connect('viewcode-find-source-info', source)
    if conflict:
        with pytest.raises(ExtensionError, match=r'Conflicting viewcode.*virtual'):
            app.build(force_all=True)
    else:
        app.build(force_all=True)
        assert not app.warning.getvalue()
        _check_source_links(app)
        assert 'virtual.html#first' in (app.outdir / 'filler-1.html').read_text()


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-labels',
    confoverrides={'html_theme': 'classic'},
)
def test_viewcode_virtual_module_labels(app: SphinxTestApp) -> None:
    _api(app, 'Example.\n')

    def attach(app: Sphinx, tree: nodes.document) -> None:
        if app.env.docname == 'zz-api':
            for name in ('a&b', 'a&b.sub'):
                tree += nodes.paragraph('', '', viewcode.make_source_link(app, name))

    app.connect('doctree-read', attach)
    app.connect('viewcode-find-source-info', lambda *_: viewcode.SourceInfo('x', {}))
    app.build()
    page = (app.outdir / '_modules/a&b/sub.html').read_text()
    assert '>a&amp;b</a>' in page
    assert '>a&amp;b.sub</a>' in page
    assert '<title>a&amp;b.sub' in page
    _check_source_links(app)


@pytest.mark.sphinx(
    'dirhtml', testroot='ext-viewcode-rewrite', srcdir='viewcode-virtual'
)
def test_viewcode_virtual_module_uri(app: SphinxTestApp) -> None:
    _api(app, 'Example.\n')

    def attach(app: Sphinx, tree: nodes.document) -> None:
        if app.env.docname == 'zz-api':
            link = viewcode.make_source_link(app, 'examples.program#1')
            tree += nodes.paragraph('', '', link)

    app.connect('doctree-read', attach)
    app.connect('viewcode-find-source-info', lambda *_: viewcode.SourceInfo('x', {}))
    app.build()
    assert (app.outdir / '_modules/examples/program#1/index.html').is_file()
    assert (
        '../_modules/examples/program%231/'
        in (app.outdir / 'zz-api/index.html').read_text()
    )
    assert 'examples/program%231/' in (app.outdir / '_modules/index.html').read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'dirhtml',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_directory_html',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_directory_html(app: SphinxTestApp) -> None:
    _api(app, '.. autoclass:: rewrite_example.Widget\n')
    app.build(force_all=True)
    module = app.outdir / '_modules/rewrite_example/core/index.html'
    assert module.exists()
    _check_source_links(app)
    _api(app, 'No requests.\n')
    app.build()
    assert not viewcode.get_source_pages(app)
    assert 'viewcode-link' not in (app.outdir / 'zz-api/index.html').read_text()
    assert module.exists()


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='test_viewcode_successful_writes',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_successful_writes(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _api(app, '.. autoclass:: rewrite_example.Widget\n')
    write_text = Path.write_text

    def fail_module(path: Path, *args: Any, **kwargs: Any) -> int:
        if path.name == 'core.html':
            message = 'test write failure'
            raise OSError(message)
        return write_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'write_text', fail_module)
    app.build(force_all=True)
    assert (app.outdir / 'zz-api.html').exists()
    assert not (app.outdir / '_modules/rewrite_example/core.html').exists()
    assert viewcode._read_links(viewcode._links_path(app)) == {'zz-api': ''}
    assert 'test write failure' in app.warning.getvalue()
    assert not (app.outdir / '.sphinx-viewcode.json').exists()


@pytest.mark.parametrize('order', [('one', 'two'), ('two', 'one')])
@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-merge-unit'
)
def test_viewcode_merge_batch_ownership(
    app: SphinxTestApp, order: tuple[str, str]
) -> None:
    state = viewcode._state(app.env)
    retained = viewcode._Request('retained', 'f', 'retained.f', True)
    state.requests['untouched'] = {retained}
    snapshot = viewcode._Snapshot('def f(): pass\n', {'f': ('def', 1, 1)}, None, None)
    for docname in order:
        other = copy(app.env)
        incoming = viewcode._State()
        request = viewcode._Request('shared', 'f', f'{docname}.f', True)
        incoming.requests = {docname: {request}, 'untouched': set()}
        incoming.bindings = {request.source_key: viewcode._Resolved('shared', 'f')}
        incoming.fresh_bindings = {request.source_key}
        incoming.sources = {'shared': snapshot}
        incoming.fresh = {'shared'}
        other.__dict__['_viewcode_state'] = incoming
        viewcode.env_merge_info(app, app.env, {docname}, other)
        viewcode.env_merge_info(app, app.env, {docname}, other)
    assert state.requests['untouched'] == {retained}
    assert set(state.requests) == {'one', 'two', 'untouched'}
    assert state.sources['shared'] == snapshot
    # A worker that no longer has requests for this document must clear
    # the previous owner, even if the environment contains inherited data.
    empty = copy(app.env)
    empty.__dict__['_viewcode_state'] = viewcode._State()
    viewcode.env_merge_info(app, app.env, {'one'}, empty)
    assert 'one' not in state.requests
    assert state.requests['two']
    viewcode.env_purge_doc(app, app.env, 'two')
    assert set(state.requests) == {'untouched'}


@pytest.mark.parametrize('module', ['index', 'sample.index'])
@pytest.mark.sphinx(
    'dirhtml', testroot='ext-viewcode-rewrite', srcdir='viewcode-collisions'
)
def test_viewcode_output_collisions(app: SphinxTestApp, module: str) -> None:
    _api(app, 'Explicit source pages.\n')

    def source(_app: Sphinx, _module: str) -> viewcode.SourceInfo:
        return viewcode.SourceInfo('example text\n', {}, lexer='none')

    def link(app: Sphinx, doctree: nodes.document) -> None:
        if app.env.docname == 'zz-api':
            paragraph = nodes.paragraph()
            paragraph += viewcode.make_source_link(app, module)
            if module != 'index':
                paragraph += viewcode.make_source_link(app, 'sample')
            doctree += paragraph

    app.connect('viewcode-find-source-info', source)
    app.connect('doctree-read', link)
    with pytest.raises(ExtensionError, match='output collision'):
        app.build(force_all=True)


@pytest.mark.parametrize('tag', [('def', True, 1), ('def', '1', 1), ('invalid', 1, 1)])
def test_viewcode_invalid_source_tags(tmp_path: Path, tag: viewcode.SourceTag) -> None:
    with pytest.raises(ExtensionError, match=r'Invalid viewcode source.*virtual'):
        viewcode._normalize(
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
    snapshot = viewcode._normalize(
        tmp_path, 'virtual', viewcode.SourceInfo('def f(): pass\n', tags)
    )
    tags.clear()
    assert snapshot.tags == {'f': ('def', 1, 1)}
    assert type(snapshot.tags['f']) is tuple
    assert pickle.loads(pickle.dumps(snapshot)) == snapshot


def test_viewcode_runtime_strings_are_pickleable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Label(str):  # ruff: ignore[subclass-builtin]
        __slots__ = ()

    def f() -> None:
        pass

    module = ModuleType('runtime_labels')
    module.__dict__['f'] = f
    f.__module__ = Label('runtime_labels')
    f.__qualname__ = Label('f')
    monkeypatch.setitem(sys.modules, module.__name__, module)
    binding = viewcode._runtime_location(module.__name__, 'f', {})
    assert binding is not None
    assert pickle.loads(pickle.dumps(binding)) == binding


def test_viewcode_provider_strings_are_pickleable(tmp_path: Path) -> None:
    class Label(str):  # ruff: ignore[subclass-builtin]
        __slots__ = ()

        def __str__(self) -> str:
            return 'formatted label'

    info = viewcode.SourceInfo(
        Label('example'), {Label('demo'): ('other', 1, 1)}, lexer=Label('text')
    )
    snapshot = viewcode._normalize(tmp_path, 'demo', info)
    assert snapshot.code == 'example'
    assert snapshot.lexer == 'text'
    assert 'demo' in snapshot.tags
    assert pickle.loads(pickle.dumps(snapshot)) == snapshot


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
    page = viewcode._Page(
        viewcode._Snapshot('line\n' * 4, tags, None, None),
        tags,
        {
            'first<&"': ('api', 'target one<&"'),
            'second': ('api', 'second'),
            'third': ('guide/usage', 'third'),
        },
    )
    for version in (1, 2):
        body = viewcode._decorate_source(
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
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-provider-priority'
)
def test_viewcode_event_precedence(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: documented()\n   :module: facade\n')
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


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-bad-location'
)
def test_viewcode_invalid_location(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: name()\n   :module: facade\n')
    app.connect('viewcode-follow-imported', lambda *_: 1)
    with pytest.raises(ExtensionError, match='viewcode-follow-imported must return'):
        app.build()


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-legacy-events'
)
def test_viewcode_legacy_events_keep_documented_names(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: Public.method()\n   :module: facade\n')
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


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-alias-tags'
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_provider_aliases(app: SphinxTestApp) -> None:
    (app.srcdir / 'facade.py').write_text(
        'from rewrite_example.core import helper as first, helper as second\n'
    )
    _api(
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


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-live-source'
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_source_only_changes(app: SphinxTestApp) -> None:
    _api(app, '.. autofunction:: rewrite_example.core.helper\n')
    app.build(force_all=True)
    filename = app.srcdir / 'rewrite_example/core.py'
    assert filename in app.env.dependencies['zz-api']
    filename.write_text(
        filename.read_text().replace('"""A helper."""', '"""A changed helper."""')
    )
    app.build()
    assert (
        'changed helper'
        in (app.outdir / '_modules/rewrite_example/core.html').read_text()
    )
    _check_source_links(app)


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-follow-option'
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_follow_option_rebuild(
    app: SphinxTestApp, make_app: Callable[..., SphinxTestApp]
) -> None:
    _api(app, '.. autoclass:: rewrite_example.Widget\n')
    app.build(force_all=True)
    assert 'core.html#Widget' in (app.outdir / 'zz-api.html').read_text()
    restored = make_app(
        'html',
        srcdir=app.srcdir,
        builddir=app.doctreedir.parent,
        confoverrides={'viewcode_follow_imported_members': False},
    )
    restored.build()
    assert 'viewcode-link' not in (restored.outdir / 'zz-api.html').read_text()
    assert not viewcode.get_source_pages(restored)


@pytest.mark.sphinx(
    'singlehtml', testroot='ext-viewcode-rewrite', srcdir='viewcode-builder-switch'
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_cached_builder_switch(
    app: SphinxTestApp, make_app: Callable[..., SphinxTestApp]
) -> None:
    _api(app, '.. autoclass:: rewrite_example.Widget\n')
    app.build(force_all=True)
    assert 'viewcode-link' not in (app.outdir / 'index.html').read_text()
    restored = make_app('html', srcdir=app.srcdir, builddir=app.doctreedir.parent)
    restored.build(force_all=True)
    assert 'core.html#Widget' in (restored.outdir / 'zz-api.html').read_text()
    _check_source_links(restored)


@pytest.mark.parametrize('parallel', [1, 2])
@pytest.mark.parametrize('producer', ['document', 'additional', 'collector'])
@pytest.mark.parametrize('buildername', ['html', 'dirhtml'])
def test_viewcode_output_takeover(
    make_app: Callable[..., SphinxTestApp],
    rootdir: Path,
    tmp_path: Path,
    parallel: int,
    producer: str,
    buildername: str,
) -> None:
    if parallel == 2 and not parallel_available:
        pytest.skip('requires parallel writers')
    srcdir = tmp_path / 'src'
    shutil.copytree(rootdir / 'test-ext-viewcode-rewrite', srcdir)
    app = make_app(
        buildername,
        srcdir=srcdir,
        parallel=parallel,
        confoverrides={'viewcode_follow_imported_members': False},
    )
    # The first document is written in the parent to warm up the templates.
    (app.srcdir / '_first.rst').write_text(':orphan:\n\nFirst\n=====\n')
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    app.connect(
        'viewcode-find-source',
        lambda _app, _module: ('def f(): pass\n', {'f': ('def', 1, 1)}),
    )
    app.build(force_all=True)
    pagename = '_modules/virtual'
    assert isinstance(app.builder, StandaloneHTMLBuilder)
    output = app.builder.get_output_path(pagename)
    assert output.is_file()
    _api(app, 'No source requests.\n')
    marker = app.srcdir / 'replacement-writer.txt'

    def writing(
        _app: Sphinx,
        name: str,
        template: str,
        context: dict[str, Any],
        doctree: Node | None,
    ) -> None:
        if name == pagename:
            marker.write_text(str(os.getpid()))

    app.connect('html-page-context', writing)
    if producer == 'document':
        (app.srcdir / '_modules').mkdir()
        (app.srcdir / '_modules/virtual.rst').write_text(
            ':orphan:\n\nReplacement\n===========\n'
        )
    elif producer == 'additional':
        app.config.html_additional_pages[pagename] = 'page.html'

        def context(
            _app: Sphinx,
            name: str,
            template: str,
            context: dict[str, Any],
            doctree: Node | None,
        ) -> None:
            if name == pagename:
                context['body'] = 'Replacement'

        app.connect('html-page-context', context)
    else:
        app.connect(
            'html-collect-pages',
            lambda _app: [(pagename, {'body': 'Replacement'}, 'page.html')],
        )
    app.build(force_all=True)
    assert marker.exists(), 'the replacement must actually be written'
    if producer == 'document':
        assert (int(marker.read_text()) != os.getpid()) == (parallel == 2)
    assert output.is_file()
    assert 'Replacement' in output.read_text()
    assert not viewcode.get_source_pages(app)
    app.build()
    assert output.is_file()
    assert 'Replacement' in output.read_text()
    assert not app.warning.getvalue()


def test_viewcode_static_descriptors(monkeypatch: pytest.MonkeyPatch) -> None:
    module = ModuleType('viewcode_descriptor_example')

    class Descriptor:
        def __get__(self, instance: object, owner: type[object]) -> object:
            pytest.fail('viewcode must not execute arbitrary class descriptors')

    class Example:
        value = Descriptor()

    module.__dict__['Example'] = Example
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert viewcode._runtime_location(module.__name__, 'Example.value', {}) is None


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    parallel=2,
    srcdir='viewcode-current-worker-bindings',
)
@pytest.mark.skipif(not parallel_available, reason='requires parallel readers')
@pytest.mark.parametrize('available', [False, True])
def test_viewcode_consumes_current_worker_bindings(
    app: SphinxTestApp, available: bool
) -> None:
    _api(app, '.. py:function:: documented()\n   :module: facade\n')
    parent_pid = os.getpid()
    parent_calls: list[str] = []

    def resolve(
        _app: Sphinx, _module: str, fullname: str
    ) -> viewcode.SourceLocation | None:
        if os.getpid() == parent_pid:
            parent_calls.append(fullname)
        else:
            (app.srcdir / f'resolved-{os.getpid()}').write_text(fullname)
        return viewcode.SourceLocation('virtual', 'implemented') if available else None

    app.connect('viewcode-resolve-source', resolve)
    app.connect(
        'viewcode-find-source-info',
        lambda _app, _module: viewcode.SourceInfo(
            'def implemented(): pass\n', {'implemented': ('def', 1, 1)}
        ),
    )
    app.build(force_all=True)
    assert list(app.srcdir.glob('resolved-*')), 'source resolution must run in workers'
    assert parent_calls == []
    assert bool(viewcode.get_source_pages(app)) == available
    for node in app.env.get_doctree('zz-api').findall(viewcode.viewcode_anchor):
        request = pickle.loads(pickle.dumps(node['request']))
        assert not hasattr(request, 'source')
        assert request.module == 'facade'
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    parallel=2,
    srcdir='viewcode-conflicting-worker-bindings',
)
@pytest.mark.skipif(not parallel_available, reason='requires parallel readers')
@pytest.mark.parametrize('missing', [False, True])
def test_viewcode_conflicting_worker_bindings(
    app: SphinxTestApp, missing: bool
) -> None:
    description = '.. py:function:: documented()\n   :module: facade\n   :no-index:\n'
    _api(app, description)
    (app.srcdir / 'filler-1.rst').write_text('First\n=====\n\n' + description)

    def resolve(
        app: Sphinx, _module: str, _fullname: str
    ) -> viewcode.SourceLocation | None:
        if app.env.docname == 'filler-1':
            return None if missing else viewcode.SourceLocation('virtual', 'first')
        return viewcode.SourceLocation('virtual', 'second')

    app.connect('viewcode-resolve-source', resolve)
    app.connect(
        'viewcode-find-source-info',
        lambda _app, _module: viewcode.SourceInfo(
            'def first(): pass\ndef second(): pass\n',
            {'first': ('def', 1, 1), 'second': ('def', 2, 2)},
        ),
    )
    with pytest.raises(
        ExtensionError, match=r'Conflicting viewcode.*facade.documented'
    ):
        app.build(force_all=True)


@pytest.mark.parametrize('parallel', [1, 2])
@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='viewcode-refresh-bindings',
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_refreshes_saved_bindings(
    app: SphinxTestApp,
    make_app: Callable[..., SphinxTestApp],
    monkeypatch: pytest.MonkeyPatch,
    parallel: int,
) -> None:
    if parallel == 2 and not parallel_available:
        pytest.skip('requires parallel readers')
    app.parallel = parallel
    module = ModuleType('facade')
    core = importlib.import_module('rewrite_example.core')
    module.__dict__['documented'] = core.helper
    monkeypatch.setitem(sys.modules, 'facade', module)
    _api(app, '.. py:function:: documented()\n   :module: facade\n')
    app.build(force_all=True)
    assert 'core.html#helper' in (app.outdir / 'zz-api.html').read_text()

    module.__dict__['documented'] = object()
    app.build()
    assert 'viewcode-link' not in (app.outdir / 'zz-api.html').read_text()
    assert not viewcode.get_source_pages(app)
    assert (app.outdir / '_modules/rewrite_example/core.html').exists()

    # Rehydrate the environment, including a previously unsuccessful binding.
    restored = make_app(
        'html', srcdir=app.srcdir, builddir=app.doctreedir.parent, parallel=parallel
    )
    module.__dict__['documented'] = core.decorated
    restored.build()
    assert 'core.html#decorated' in (restored.outdir / 'zz-api.html').read_text()
    _check_source_links(restored)


def test_viewcode_shares_resolved_module_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = ModuleType('viewcode_path_example')
    filename = tmp_path / 'example.py'
    module.__file__ = str(filename)

    def first() -> None:
        pass

    def second() -> None:
        pass

    module.__dict__.update(first=first, second=second)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    paths: dict[str, Path] = {}
    first_binding = viewcode._runtime_location(module.__name__, 'first', paths)
    second_binding = viewcode._runtime_location(module.__name__, 'second', paths)
    assert first_binding is not None
    assert second_binding is not None
    assert first_binding.dependencies == (filename,)
    assert first_binding.dependencies[0] is second_binding.dependencies[0]


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-distinct-dependencies'
)
def test_viewcode_registers_distinct_dependencies(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    filename = Path(app.srcdir / 'source.py')
    binding = viewcode._Resolved('virtual', 'f', dependencies=(filename,))
    snapshot = viewcode._Snapshot('def f(): pass\n', {}, filename, None)
    calls: list[Path] = []
    note_dependency = app.env.note_dependency

    def note(path: Path, *, docname: str | None = None) -> None:
        calls.append(path)
        note_dependency(path, docname=docname)

    monkeypatch.setattr(app.env, 'note_dependency', note)
    viewcode._dependencies(app, 'zz-api', binding, snapshot)
    viewcode._dependencies(app, 'zz-api', binding, snapshot)
    assert calls == [filename]
    assert filename in app.env.dependencies['zz-api']


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-module-invalidation'
)
def test_viewcode_compares_source_once_per_module(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    info = viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)})
    state = viewcode._state(app.env)
    state.sources['virtual'] = viewcode._normalize(app.srcdir, 'virtual', info)
    state.requests['zz-api'] = {
        viewcode._Request('virtual', 'f', f'target-{n}', True) for n in range(40)
    }
    state.bindings['virtual', 'f', True] = viewcode._Resolved('virtual', 'f')
    comparisons = 0
    equal = viewcode._Snapshot.__eq__

    def compare(snapshot: viewcode._Snapshot, other: object) -> bool:
        nonlocal comparisons
        comparisons += 1
        return equal(snapshot, other)

    monkeypatch.setattr(viewcode._Snapshot, '__eq__', compare)
    app.connect('viewcode-find-source-info', lambda _app, _module: info)
    docnames: list[str] = []
    viewcode.env_before_read_docs(app, app.env, docnames)
    assert not docnames
    assert comparisons == 1


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-unavailable-source'
)
def test_viewcode_caches_source_without_filename(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def unavailable(module: str) -> tuple[None, None]:
        calls.append(module)
        return None, None

    monkeypatch.setattr(ModuleAnalyzer, 'get_module_source', unavailable)
    assert viewcode._acquire(app, 'virtual') is None
    assert viewcode._acquire(app, 'virtual') is None
    assert calls == ['virtual']


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='viewcode-coordinate-lexer',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_preserves_highlight_coordinates(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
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


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    freshenv=True,
    srcdir='viewcode-physical-lines',
    confoverrides={
        'viewcode_follow_imported_members': False,
        'viewcode_line_numbers': True,
    },
)
def test_viewcode_physical_lines(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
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


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-highlight-options'
)
@pytest.mark.parametrize('language', ['default', 'py', 'python', 'none'])
def test_viewcode_highlight_options(
    app: SphinxTestApp, language: str, highlight_spy: Mock
) -> None:
    snapshot = viewcode._Snapshot('a\tb\n', {}, None, language)
    for width in (4, 8, 8):
        app.config.highlight_options = {language: {'tabsize': width}}
        body = viewcode._highlight_source(app, snapshot)
        assert 'a' + ' ' * (width - 1) + 'b' in re.sub('<[^>]+>', '', body)
    assert [call.args[1].tabsize for call in highlight_spy.call_args_list] == [4, 8]


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-silent-retry'
)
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

    snapshot = viewcode._Snapshot('reST ``like`` text\n', {}, None, 'default')
    plain = viewcode._highlight_source(app, snapshot)
    with monkeypatch.context() as patch:
        patch.setitem(lexer_classes, 'none', CustomText)
        for _ in range(2):
            assert '<span class="n">' in viewcode._highlight_source(app, snapshot)
    assert viewcode._highlight_source(app, snapshot) == plain
    assert highlight_spy.call_count == 8  # Four attempts, each with a retry.
    assert not list((app.doctreedir / 'viewcode').rglob('*.json'))
    assert not app.warning.getvalue()


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-visibility',
)
def test_viewcode_visible_requests(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: facade\n')
    app.connect('viewcode-follow-imported', lambda *_: 'virtual')
    (app.srcdir / 'filler-1.rst').write_text(
        'First\n=====\n\n.. only:: latex\n\n   .. py:function:: f()\n      :module: virtual\n      :no-index-entry:\n'
    )
    app.connect(
        'viewcode-find-source-info',
        lambda *_: viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)}),
    )

    def explicit(app: Sphinx, doctree: Node) -> None:
        if app.env.docname == 'zz-api':
            assert isinstance(doctree, nodes.document)
            viewcode.make_source_link(app, 'detached')
            for expr in ('latex', 'html'):
                condition = addnodes.only(expr=expr)
                condition += nodes.paragraph(
                    '', '', viewcode.make_source_link(app, 'shared')
                )
                if expr == 'latex':
                    condition += nodes.paragraph(
                        '', '', viewcode.make_source_link(app, 'hidden')
                    )
                doctree += condition

    app.connect('doctree-read', explicit, priority=999)
    app.build(force_all=True)
    assert set(viewcode.get_source_pages(app)) == {'virtual', 'shared'}
    assert (
        '../zz-api.html#facade.f' in (app.outdir / '_modules/virtual.html').read_text()
    )
    assert not app.warning.getvalue()
    assert '_modules/shared.html' in (app.outdir / 'zz-api.html').read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-retired-request',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_retired_provider(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    filename = app.srcdir / 'provider.py'
    filename.write_text('def f(): pass\n')
    app.connect(
        'viewcode-find-source-info',
        lambda *_: viewcode.SourceInfo(
            filename.read_text(), {'f': ('def', 1, 1)}, filename
        ),
    )
    app.build(force_all=True)
    assert viewcode.get_source_pages(app)
    _api(app, 'No requests.\n')
    filename.unlink()
    app.build()
    assert not viewcode.get_source_pages(app)


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-generated-request'
)
def test_viewcode_generated_request_retired(app: SphinxTestApp) -> None:
    available = True

    def generate(app: Sphinx, tree: nodes.document) -> None:
        if app.env.docname == 'zz-api' and available:
            tree += nodes.paragraph('', '', viewcode.make_source_link(app, 'demo'))

    def provide(_app: Sphinx, module: str) -> viewcode.SourceInfo:
        assert available
        assert module == 'demo'
        return viewcode.SourceInfo('example = 1', {})

    _api(app, 'Generated content.\n')
    app.connect('doctree-read', generate)
    app.connect('viewcode-find-source-info', provide)
    app.connect('env-get-outdated', lambda *_: ['zz-api'], priority=100)
    app.build()
    assert viewcode.get_source_pages(app) == {'demo': '_modules/demo'}
    available = False
    app.build()
    assert not viewcode.get_source_pages(app)
    assert 'demo.html' not in (app.outdir / 'zz-api.html').read_text()


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-live-imports'
)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_import_refresh_boundary(app: SphinxTestApp) -> None:
    facade = app.srcdir / 'example_facade.py'
    facade.write_text('from rewrite_example.core import helper as f\n')
    _api(app, '.. py:function:: f()\n   :module: example_facade\n')
    output = app.outdir / 'zz-api.html'
    app.build(force_all=True)
    assert 'core.html#helper' in output.read_text()

    # The host owns the lifetime of imported modules. A build must not
    # execute their initialization code again.
    facade.write_text('from rewrite_example.core import decorated as f\n')
    app.build()
    assert 'core.html#helper' in output.read_text()

    subprocess.run(
        [
            sys.executable,
            '-m',
            'sphinx',
            '-q',
            '-W',
            '-d',
            app.doctreedir,
            app.srcdir,
            app.outdir,
        ],
        check=True,
    )
    assert 'core.html#decorated' in output.read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-cancelled-read',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_cancelled_reread(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    info = viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)})
    app.connect('viewcode-find-source-info', lambda *_: info)
    app.build(force_all=True)

    def skip_api(_app: Sphinx, _env: BuildEnvironment, docnames: list[str]) -> None:
        docnames.remove('zz-api')

    app.connect('env-before-read-docs', skip_api)
    info = viewcode.SourceInfo('def f(): return 42\n', {'f': ('def', 1, 1)})
    _api(app, 'Would remove the request if reread.\n')
    app.build()
    assert '42' in (app.outdir / '_modules/virtual.html').read_text()
    _check_source_links(app)
    info = viewcode.SourceInfo('# No longer defined.\n', {})
    app.build()
    assert 'virtual.html#f' not in (app.outdir / 'zz-api.html').read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-missing-id'
)
def test_viewcode_missing_explicit_target(app: SphinxTestApp) -> None:
    _api(app, 'Example.\n')

    def attach(app: Sphinx, tree: nodes.document) -> None:
        if app.env.docname == 'zz-api':
            link = viewcode.make_source_link(app, 'demo', 'f', target_id='absent')
            tree += nodes.paragraph('', '', link)

    app.connect('doctree-read', attach)
    app.connect(
        'viewcode-find-source-info',
        lambda *_: viewcode.SourceInfo('def f(): pass', {'f': ('def', 1, 1)}),
    )
    app.build()
    assert 'demo.html#f' in (app.outdir / 'zz-api.html').read_text()
    assert 'viewcode-back' not in (app.outdir / '_modules/demo.html').read_text()
    assert 'absent' in app.warning.getvalue()
    assert '[viewcode.target]' in app.warning.getvalue()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-explicit-target'
)
def test_viewcode_explicit_target_visibility(
    app: SphinxTestApp, make_app: Callable[..., SphinxTestApp]
) -> None:
    _api(app, '.. only:: public\n\n   .. _example-target:\n\n   Example text.\n')

    def source(_app: Sphinx, _module: str) -> viewcode.SourceInfo:
        return viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)})

    def explicit(app: Sphinx, doctree: Node) -> None:
        if app.env.docname == 'zz-api':
            assert isinstance(doctree, nodes.document)
            doctree += nodes.paragraph(
                '',
                '',
                viewcode.make_source_link(
                    app, 'virtual', 'f', target_id='example-target'
                ),
            )

    app.connect('viewcode-find-source-info', source)
    app.connect('doctree-read', explicit)
    app.build(force_all=True)
    output = app.outdir / '_modules/virtual.html'
    assert 'viewcode-back' not in output.read_text()
    assert 'virtual.html#f' in (app.outdir / 'zz-api.html').read_text()
    app.cleanup()
    sibling = app.srcdir / 'filler-1.rst'
    owner = app.outdir / 'zz-api.html'
    for public in (True, False, True):
        restored = make_app(
            'html',
            srcdir=app.srcdir,
            builddir=app.doctreedir.parent,
            tags=['public'] if public else [],
        )
        restored.connect('viewcode-find-source-info', source)
        restored.connect('doctree-read', explicit)
        restored.build(filenames=[sibling])
        assert ('../zz-api.html#example-target' in output.read_text()) == public
        assert ('id="example-target"' in owner.read_text()) == public
        assert 'virtual.html#f' in owner.read_text()
        _check_source_links(restored)
        restored.cleanup()


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-custom-renderer',
    confoverrides={'viewcode_follow_imported_members': False},
)
@pytest.mark.parametrize('component', ['instance', 'subclass', 'formatter', 'lexer'])
def test_viewcode_custom_highlight_dispatch(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch, component: str
) -> None:
    from pygments.formatters.html import HtmlFormatter
    from pygments.lexer import Lexer
    from pygments.token import Name

    _api(app, '.. py:function:: f()\n   :module: virtual\n')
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


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-bad-renderer'
)
def test_viewcode_rejects_lost_lines(app: SphinxTestApp) -> None:
    snapshot = viewcode._Snapshot('\nline\n', {}, None, 'none')
    page = viewcode._Page(snapshot, {'f': ('def', 2, 2)})
    with pytest.raises(ExtensionError, match=r'PygmentsBridge.*virtual'):
        viewcode._decorate_source(app, 'virtual', page, '<pre>line\n</pre>')


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-legacy-options',
    confoverrides={'highlight_options': {'tabsize': 4, 'stripall': True}},
)
def test_viewcode_legacy_highlight_options(app: SphinxTestApp) -> None:
    snapshot = viewcode._Snapshot('\na\tb\n', {}, None, None)
    body = viewcode._highlight_source(app, snapshot)
    assert '\na   b\n' in re.sub('<[^>]+>', '', body)
    assert app.config.highlight_options['default']['stripall'] is True


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-retained-owner'
)
def test_viewcode_refreshes_retained_owner(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: facade\n')
    (app.srcdir / 'filler-1.rst').write_text(
        'First\n=====\n\n.. py:function:: f()\n   :module: other\n'
    )
    app.connect('viewcode-follow-imported', lambda *_: 'virtual')
    info = viewcode.SourceInfo('def f(): pass\n', {'f': ('def', 1, 1)})
    app.connect('viewcode-find-source-info', lambda *_: info)
    app.build(force_all=True)
    _api(app, 'No requests.\n')
    info = viewcode.SourceInfo('def f(): return 42\n', {'f': ('def', 1, 1)})
    app.build()
    page = (app.outdir / '_modules/virtual.html').read_text()
    assert '42' in page
    assert '../filler-1.html#other.f' in page
    assert 'virtual.html#f' not in (app.outdir / 'zz-api.html').read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-replacement',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_extra_path_takeover(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    app.connect(
        'viewcode-find-source', lambda *_: ('def f(): pass\n', {'f': ('def', 1, 1)})
    )
    app.build(force_all=True)
    source = app.outdir / '_modules/virtual.html'
    assert 'id="f"' in source.read_text()
    _api(app, 'No requests.\n')
    extra = app.srcdir / 'assets/_modules'
    extra.mkdir(parents=True)
    (extra / 'virtual.html').write_bytes(b'replacement')
    app.config.html_extra_path = ['assets']
    app.build()
    assert source.read_bytes() == b'replacement'
    app.config.html_extra_path = []
    source.write_bytes(b'changed externally')
    app.build()
    assert source.read_bytes() == b'changed externally'


@pytest.mark.sphinx('html', testroot='ext-viewcode-rewrite', srcdir='viewcode-menu')
def test_viewcode_menu_dependency(app: SphinxTestApp) -> None:
    def menu(
        app: Sphinx,
        name: str,
        template: str,
        context: dict[str, Any],
        tree: Node | None,
    ) -> None:
        if name == 'filler-1':
            for page in viewcode.get_source_pages(app).values():
                uri = app.builder.get_relative_uri(name, page)
                context['body'] += f'<a href="{uri}">Browse source</a>'

    def attach(app: Sphinx, tree: nodes.document) -> None:
        if app.env.docname == 'zz-api' and 'Example' in tree.astext():
            tree += nodes.paragraph('', '', viewcode.make_source_link(app, 'demo'))

    app.connect('env-updated', lambda app, env: ['filler-1'])
    app.connect('html-page-context', menu)
    app.connect('doctree-read', attach)
    app.connect('viewcode-find-source-info', lambda *_: viewcode.SourceInfo('x', {}))
    output = app.outdir / 'filler-1.html'
    for targeted in (False, True):
        _api(app, 'Example.\n')
        app.build()
        assert '_modules/demo.html' in output.read_text()
        _check_source_links(app)
        _api(app, 'Removed.\n')
        if targeted:
            app.build(filenames=[app.srcdir / 'zz-api.rst'])
        else:
            app.build()
        assert '_modules/demo.html' not in output.read_text()
    assert not app.warning.getvalue()


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-targeted',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_targeted_writes(app: SphinxTestApp) -> None:
    assert isinstance(app.builder, StandaloneHTMLBuilder)
    app.builder.search = False
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    sibling = app.srcdir / 'filler-1.rst'
    sibling.write_text(
        'Sibling\n=======\n\n.. py:function:: g()\n   :module: virtual\n'
    )
    tags = {'f': ('def', 1, 1), 'g': ('def', 2, 2)}
    app.connect(
        'viewcode-find-source', lambda *_: ('def f(): pass\ndef g(): pass\n', tags)
    )
    app.build(filenames=[sibling])
    page = app.outdir / 'zz-api.html'
    assert 'virtual.html#f' in page.read_text()
    assert not (app.outdir / 'filler-2.html').exists()
    del tags['f']
    app.build(filenames=[sibling])
    assert 'virtual.html#f' not in page.read_text()
    assert 'id="f"' not in (app.outdir / '_modules/virtual.html').read_text()
    _check_source_links(app)
    app.build()
    assert 'virtual.html#f' not in page.read_text()
    tags['f'] = ('def', 1, 1)
    app.build(filenames=[sibling])
    assert 'virtual.html#f' in page.read_text()
    _api(app, 'No source requests.\n')
    app.build(filenames=[sibling])
    assert 'virtual.html#f' not in page.read_text()
    _check_source_links(app)


@pytest.mark.sphinx('html', testroot='ext-viewcode-rewrite', srcdir='viewcode-zip')
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_zip_dependency(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = app.srcdir / 'source.zip'
    with ZipFile(archive, 'w') as package:
        package.writestr('viewcode_zipped.py', 'def f(): pass\n')
    monkeypatch.syspath_prepend(str(archive))
    _api(app, '.. py:function:: f()\n   :module: viewcode_zipped\n')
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


_EPUB_CONFIG = {
    'project': 'Probe',
    'version': '1.0',
    'author': 'Writer',
    'copyright': '2026, Writer',
    'epub_author': 'Writer',
    'epub_publisher': 'Publisher',
    'epub_copyright': '2026, Writer',
    'epub_identifier': 'probe',
    'epub_scheme': 'URL',
    'epub_uid': 'probe',
    'epub_title': 'Probe',
    'viewcode_enable_epub': True,
    'viewcode_follow_imported_members': False,
}


# Import the builder at collection so rollback_sysmodules preserves its base class.
@pytest.mark.sphinx(
    Epub3Builder.name,
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-epub-target',
    confoverrides=_EPUB_CONFIG,
)
def test_viewcode_epub_target(app: SphinxTestApp) -> None:
    _api(app, 'Example.\n')

    def attach(app: Sphinx, tree: nodes.document) -> None:
        if app.env.docname == 'zz-api':
            target = nodes.target('', '', ids=['demo:section'])
            tree += target
            tree.note_explicit_target(target)
            link = viewcode.make_source_link(
                app, 'virtual', 'f', target_id='demo:section'
            )
            tree += nodes.paragraph('', '', link)
            previous = nodes.paragraph('', 'Different', ids=['demo-other'])
            tree += previous
            tree.note_explicit_target(previous)
            paragraph = nodes.paragraph('', 'Other', ids=['demo:other'])
            tree += paragraph
            tree.note_explicit_target(paragraph)
            tree += nodes.paragraph(
                '',
                '',
                viewcode.make_source_link(app, 'virtual', 'g', target_id='demo:other'),
            )

    app.connect('doctree-read', attach)
    app.connect(
        'viewcode-find-source',
        lambda *_: (
            'def f(): pass\ndef g(): pass\n',
            {'f': ('def', 1, 1), 'g': ('def', 2, 2)},
        ),
    )
    app.build()
    with ZipFile(app.outdir / 'Probe.epub') as book:
        owner = book.read('zz-api.xhtml')
        source = book.read('_modules/virtual.xhtml')
        assert b'id="demo-section"' in owner
        assert b'../zz-api.xhtml#demo-section' in source
        # The EPUB writer leaves IDs on unrelated paragraphs unchanged.
        assert owner.count(b'id="demo-other"') == 1
        assert b'id="demo:other"' in owner
        assert b'../zz-api.xhtml#demo%3Aother' in source


@pytest.mark.sphinx(
    'epub',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-epub-delivery',
    confoverrides=_EPUB_CONFIG,
)
def test_viewcode_epub_delivery(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    app.connect(
        'viewcode-find-source', lambda *_: ('def f(): pass\n', {'f': ('def', 1, 1)})
    )
    module = '_modules/virtual.xhtml'
    overview = '_modules/index.xhtml'

    def check(published: bool) -> None:
        app.build()
        assert not app.warning.getvalue()
        with ZipFile(app.outdir / 'Probe.epub') as book:
            content = book.read('content.opf')
            for name in (overview, module):
                assert (name in book.namelist()) == published
                assert (name.encode() in content) == published
            assert (b'virtual.xhtml#f' in book.read('zz-api.xhtml')) == published

    check(True)
    check(True)
    _api(app, 'No requests.\n')
    check(False)
    check(False)
    assert (app.outdir / module).is_file()
    (app.outdir / module).write_bytes(b'Replacement')
    app.build()
    with ZipFile(app.outdir / 'Probe.epub') as book:
        assert book.read(module) == b'Replacement'
        assert overview not in book.namelist()


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-retry-writes',
    confoverrides={'viewcode_follow_imported_members': False},
)
@pytest.mark.parametrize(
    'failure',
    [
        'render',
        'write',
        pytest.param(
            'worker',
            marks=[
                pytest.mark.sphinx(parallel=2),
                pytest.mark.skipif(not parallel_available, reason='requires fork'),
            ],
        ),
    ],
)
def test_viewcode_retry_writes(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    tags = {'f': ('def', 1, 1)}
    app.connect('viewcode-find-source', lambda *_: ('def f(): pass\n', tags))
    app.build()
    owner = app.outdir / 'zz-api.html'
    assert 'virtual.html#f' in owner.read_text()

    # With parallel writing the first document stays in the parent.
    sibling = app.srcdir / 'filler-1.rst'
    parent = os.getpid()
    render = StandaloneHTMLBuilder._render_page
    write = Path.write_text

    def fail_render(
        builder: StandaloneHTMLBuilder, template: str, ctx: dict[str, Any]
    ) -> str:
        if ctx['pagename'] == 'zz-api':
            raise UnicodeError
        return render(builder, template, ctx)

    def fail_write(path: Path, data: str, **kwargs: Any) -> int:
        if path == owner:
            assert (os.getpid() != parent) == (failure == 'worker')
            msg = 'page unavailable'
            raise OSError(msg)
        return write(path, data, **kwargs)

    tags.clear()
    with monkeypatch.context() as patch:
        if failure == 'render':
            patch.setattr(StandaloneHTMLBuilder, '_render_page', fail_render)
        else:
            patch.setattr(Path, 'write_text', fail_write)
        app.build(filenames=[sibling])
    assert 'virtual.html#f' in owner.read_text()
    assert 'zz-api' in app.warning.getvalue()

    # A subsequent successful retry must clear the pending write even if
    # another diagnostic is emitted while writing the document.
    written: list[str] = []

    def warn(_app: Sphinx, _tree: nodes.document, docname: str) -> None:
        written.append(docname)
        if docname == 'zz-api':
            logging.getLogger(__name__).warning('unrelated warning')

    app.connect('doctree-resolved', warn)
    app.build(filenames=[sibling])
    assert 'virtual.html#f' not in owner.read_text()
    assert 'unrelated warning' in app.warning.getvalue()
    written.clear()
    app.build(filenames=[sibling])
    assert 'zz-api' not in written


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-warnings',
    confoverrides={'viewcode_follow_imported_members': False},
)
@pytest.mark.parametrize('writer', ['custom', 'strict'])
def test_viewcode_unconfirmed_warning(app: SphinxTestApp, writer: str) -> None:
    if writer == 'custom':
        # A third-party writer may report failures only through warnings.
        class CustomBuilder(StandaloneHTMLBuilder):
            pass

        app.builder = CustomBuilder(app, app.env)
        app.builder.init()
    else:
        app._fail_on_warnings = True

    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    app.connect(
        'viewcode-find-source',
        lambda *_: ('def f(): pass\n', {'f': ('def', 1, 1)}),
    )
    logging.getLogger(__name__).warning('unconfirmed write')
    app.build()
    assert app.statuscode == (1 if writer == 'strict' else 0)

    written: list[str] = []
    app.connect('doctree-resolved', lambda _app, _tree, name: written.append(name))
    app.build(filenames=[app.srcdir / 'filler-1.rst'])
    assert 'zz-api' in written


@pytest.mark.parametrize('bad_data', [None, 'not json', '[]', '{"api": null}'])
def test_viewcode_link_record_read_failure(
    tmp_path: Path, bad_data: str | None
) -> None:
    path = tmp_path / 'record.json'
    assert viewcode._read_links(path) is None
    if bad_data is None:
        path.mkdir()
    else:
        path.write_text(bad_data, encoding='utf8')
    with pytest.raises(ExtensionError, match='viewcode link record'):
        viewcode._read_links(path)


@pytest.mark.sphinx(
    'html', testroot='ext-viewcode-rewrite', srcdir='viewcode-record-failure'
)
@pytest.mark.parametrize('fail_on', [1, 2])
def test_viewcode_link_record_failure(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch, fail_on: int
) -> None:
    _api(app, '.. py:function:: f()\n   :module: public\n')
    member = 'f'
    app.connect(
        'viewcode-resolve-source', lambda *_: viewcode.SourceLocation('virtual', member)
    )
    app.connect(
        'viewcode-find-source',
        lambda *_: (
            'def f(): pass\ndef g(): pass\n',
            {'f': ('def', 1, 1), 'g': ('def', 2, 2)},
        ),
    )
    app.build()
    sibling = app.srcdir / 'filler-1.rst'
    owner = app.outdir / 'zz-api.html'
    assert 'virtual.html#f' in owner.read_text()
    record = viewcode._links_path(app)
    replace_file = Path.replace
    writes = 0

    def fail_record(path: Path, target: Path) -> Path:
        nonlocal writes
        if target == record:
            writes += 1
            if writes == fail_on:
                msg = 'record unavailable'
                raise OSError(msg)
        return replace_file(path, target)

    member = 'g'
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'replace', fail_record)
        if fail_on == 1:
            with pytest.raises(ExtensionError, match='record unavailable'):
                app.build(filenames=[sibling])
            assert 'virtual.html#f' in owner.read_text()
        else:
            app.build(filenames=[sibling])
            assert 'virtual.html#g' in owner.read_text()
    member = 'f'
    app.build(filenames=[sibling])
    assert 'virtual.html#f' in owner.read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-recover-links',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_targeted_recovery(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    tags = {'f': ('def', 1, 1)}
    app.connect('viewcode-find-source', lambda *_: ('def f(): pass\n', tags))
    app.build(force_all=True)
    sibling = app.srcdir / 'filler-1.rst'
    owner = app.outdir / 'zz-api.html'
    owner.unlink()
    app.build(filenames=[sibling])
    assert 'virtual.html#f' in owner.read_text()
    viewcode._links_path(app).unlink()
    tags.clear()
    app.build(filenames=[sibling])
    assert 'virtual.html#f' not in owner.read_text()

    def interrupt(_app: Sphinx) -> None:
        msg = 'interrupted during page collection'
        raise RuntimeError(msg)

    tags['f'] = ('def', 1, 1)
    listener = app.connect('html-collect-pages', interrupt)
    with pytest.raises(ExtensionError, match='interrupted during page collection'):
        app.build(filenames=[sibling])
    app.disconnect(listener)
    assert 'virtual.html#f' in owner.read_text()
    tags.clear()
    app.build(filenames=[sibling])
    assert 'virtual.html#f' not in owner.read_text()


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-shared-doctrees',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_shared_doctrees(app: SphinxTestApp) -> None:
    _api(app, '.. py:function:: f()\n   :module: virtual\n')
    tags = {'f': ('def', 1, 1)}
    app.connect('viewcode-find-source', lambda *_: ('def f(): pass\n', tags))
    app.build(force_all=True)
    first = app.outdir
    second = first.with_name('other-html')
    second.mkdir()
    app.outdir = app.builder.outdir = second
    app.build(force_all=True)
    tags.clear()
    app.build()
    assert 'virtual.html#f' not in (second / 'zz-api.html').read_text()
    app.outdir = app.builder.outdir = first
    app.build()
    assert 'virtual.html#f' not in (first / 'zz-api.html').read_text()
    written: list[str] = []
    app.connect('doctree-resolved', lambda _app, _tree, name: written.append(name))
    app.build()
    assert written == []


@pytest.mark.sphinx(
    'html',
    testroot='ext-viewcode-rewrite',
    srcdir='viewcode-targeted-tags',
    confoverrides={'viewcode_follow_imported_members': False},
    tags=['published'],
)
def test_viewcode_targeted_tags(
    app: SphinxTestApp, make_app: Callable[..., SphinxTestApp]
) -> None:
    _api(
        app, '.. only:: published\n\n   .. py:function:: f()\n      :module: virtual\n'
    )
    sibling = app.srcdir / 'filler-1.rst'
    sibling.write_text(
        'Sibling\n=======\n\n.. py:function:: g()\n   :module: virtual\n'
    )

    def source(_app: Sphinx, _module: str) -> viewcode.SourceInfo:
        return viewcode.SourceInfo(
            'def f(): pass\ndef g(): pass\n', {'f': ('def', 1, 1), 'g': ('def', 2, 2)}
        )

    app.connect('viewcode-find-source-info', source)
    app.build(force_all=True)
    assert 'virtual.html#f' in (app.outdir / 'zz-api.html').read_text()
    app.cleanup()
    for published, suffix in [
        (False, '.html'),
        (True, '.html'),
        (True, '.htm'),
        (False, '.htm'),
        (False, '.html'),
    ]:
        restored = make_app(
            'html',
            srcdir=app.srcdir,
            builddir=app.doctreedir.parent,
            tags=['published'] if published else [],
            confoverrides={
                'viewcode_follow_imported_members': False,
                'html_file_suffix': suffix,
            },
        )
        restored.connect('viewcode-find-source-info', source)
        restored.build(filenames=[sibling])
        owner = (restored.outdir / f'zz-api{suffix}').read_text()
        assert (f'virtual{suffix}#f' in owner) == published
        module = (restored.outdir / f'_modules/virtual{suffix}').read_text()
        assert ('id="f"' in module) == published
        assert (f'zz-api{suffix}#virtual.f' in module) == published
        restored.cleanup()


@pytest.mark.parametrize('cache', ['.doctrees', 'nested/doctrees'])
def test_viewcode_epub_toggle(tmp_path: Path, cache: str) -> None:
    src = tmp_path / 'src'
    out = tmp_path / 'out'
    src.mkdir()
    (src / 'conf.py').write_text("""
extensions = ['sphinx.ext.viewcode']
project = 'Probe'
version = '1.0'
author = epub_author = epub_publisher = 'Writer'
copyright = epub_copyright = '2026, Writer'
epub_identifier = epub_uid = 'probe'
epub_scheme = 'URL'
epub_title = 'Probe'
viewcode_follow_imported_members = False

def setup(app):
    app.connect('viewcode-find-source', lambda *_: ('def f(): pass', {'f': ('def', 1, 1)}))
""")
    (src / 'index.rst').write_text(
        'API\n===\n\n.. py:function:: f()\n   :module: virtual\n'
    )
    command = [sys.executable, '-m', 'sphinx', '-q', '-W', '-b', 'epub']
    if cache != '.doctrees':
        command.extend(['-d', str(out / cache)])
    for enabled in (False, True, True, False):
        subprocess.run(
            [*command, '-D', f'viewcode_enable_epub={int(enabled)}', src, out],
            check=True,
        )
        with ZipFile(out / 'Probe.epub') as book:
            assert not any(name.startswith(cache + '/') for name in book.namelist())
            assert (b'virtual.xhtml#f' in book.read('index.xhtml')) == enabled
            assert ('_modules/virtual.xhtml' in book.namelist()) == enabled
            assert (b'_modules/virtual.xhtml' in book.read('content.opf')) == enabled
