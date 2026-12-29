"""Source links in Python descriptions, imported members and module indexes."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pygments
import pytest

from sphinx._cli.util.errors import strip_escape_sequences
from sphinx.builders.html import StandaloneHTMLBuilder
from sphinx.ext.viewcode import _html
from sphinx.util.parallel import parallel_available

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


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

    assert result.count('this is Class3') == 2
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
    app.build(force_all=True)

    result = check_viewcode_output(app)
    assert 'class="linenos">' not in result


@pytest.mark.sphinx('epub', testroot='ext-viewcode')
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_epub_default(app: SphinxTestApp) -> None:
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
@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_unused_source_module(
    app: SphinxTestApp, parallel: int, merged_batches: list[set[str]]
) -> None:
    assert app.parallel == parallel
    app.build(force_all=True)
    assert not app.warning.getvalue()
    assert 'viewcode-link' not in (app.outdir / 'zz-api.html').read_text()
    assert not (app.outdir / '_modules/index.html').exists()
    assert not (app.outdir / '_modules/rewrite_example/_types.html').exists()
    if parallel == 2:
        assert any('zz-api' in batch for batch in merged_batches)
    else:
        assert not merged_batches


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_no_index_and_line_number_update(app: SphinxTestApp) -> None:
    _write_api(app, '.. autoclass:: rewrite_example.Widget\n   :no-index:\n')
    app.build(force_all=True)
    module = app.outdir / '_modules/rewrite_example/core.html'
    assert 'viewcode-back' not in module.read_text()
    assert 'core.html#Widget' in (app.outdir / 'zz-api.html').read_text()
    app.config.viewcode_line_numbers = True
    app.build(force_all=True)
    assert 'class="linenos"' in module.read_text()
    _check_source_links(app)


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_multiple_owners(app: SphinxTestApp) -> None:
    assert isinstance(app.builder, StandaloneHTMLBuilder)
    # Isolate source ownership from search's stale entries on document deletion.
    app.builder.search = False
    _write_api(app, '.. autoclass:: rewrite_example.core.Widget\n')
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
    testroot='ext-viewcode',
    freshenv=True,
    verbosity=1,
)
def test_collect_pages_ignores_unused_modules(app: SphinxTestApp) -> None:
    code = 'def function():\n    pass\n'
    tags = {'function': ('def', 1, 2)}
    entries = {
        'sample': (code, tags, {}),
        'sample.child': (
            code,
            tags,
            {'function': {('index', 'sample.child.function')}},
        ),
        'unavailable': False,
    }
    app.env._viewcode_modules = entries  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
    app.status.seek(0)
    app.status.truncate()

    pages = {
        pagename: context for pagename, context, _template in _html.collect_pages(app)
    }

    assert set(pages) == {'_modules/sample/child', '_modules/index'}
    assert pages['_modules/sample/child']['parents'] == [
        {'link': '../index.html', 'title': 'Module code'}
    ]

    index_body = pages['_modules/index']['body']
    assert '<a href="sample/child.html">sample.child</a>' in index_body
    assert '<a href="sample.html">sample</a>' not in index_body
    assert '<a href="unavailable.html">unavailable</a>' not in index_body

    status = strip_escape_sequences(app.status.getvalue())
    assert re.findall(r'highlighting module code\.\.\. .*', status) == [
        'highlighting module code... [100%] sample.child'
    ]
    assert app.env._viewcode_modules is entries  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]


@pytest.mark.parametrize(
    'parallel',
    [
        pytest.param(
            1, marks=pytest.mark.sphinx(parallel=1, srcdir='backlinks-serial')
        ),
        pytest.param(
            2,
            marks=[
                pytest.mark.sphinx(parallel=2, srcdir='backlinks-parallel'),
                pytest.mark.skipif(
                    not parallel_available, reason='requires parallel readers'
                ),
            ],
        ),
    ],
)
@pytest.mark.sphinx(
    'html', testroot='basic', confoverrides={'extensions': ['sphinx.ext.viewcode']}
)
def test_viewcode_imported_backlinks(app: SphinxTestApp, parallel: int) -> None:
    (app.srcdir / 'index.rst').write_text(
        'API\n===\n\n.. toctree::\n\n   api\n   sub\n'
    )
    for doc, module, name in [('api', 'pkg', 'first'), ('sub', 'pkg.sub', 'second')]:
        (app.srcdir / f'{doc}.rst').write_text(
            f'Functions\n=========\n\n.. py:module:: {module}\n\n'
            f'.. py:function:: {name}()\n\n.. py:function:: shared()\n'
        )
    app.connect('viewcode-follow-imported', lambda *_: 'pkg.sub')
    app.connect(
        'viewcode-find-source',
        lambda *_: (
            'def first(): pass\ndef second(): pass\ndef shared(): pass\n',
            {'first': ('def', 1, 1), 'second': ('def', 2, 2), 'shared': ('def', 3, 3)},
        ),
    )
    merged: set[str] = set()
    app.connect('env-merge-info', lambda _app, _env, docs, _other: merged.update(docs))
    app.build()
    assert not app.warning.getvalue()
    if parallel == 2:
        assert {'api', 'sub'} <= merged
    page = (app.outdir / '_modules/pkg/sub.html').read_text(encoding='utf-8')
    links = set(re.findall(r'class="viewcode-back" href="\.\./\.\./([^"]+)"', page))
    assert links == {
        'api.html#pkg.first',
        'sub.html#pkg.sub.second',
        'api.html#pkg.shared',
    }
    for link in links:
        doc, target = link.split('#')
        assert f'id="{target}"' in (app.outdir / doc).read_text(encoding='utf-8')

    # Rereading one description must not discard the other page's target.
    (app.srcdir / 'api.rst').write_text('Functions\n=========\n')
    merged.clear()
    app.build(filenames=[app.srcdir / 'api.rst'])
    assert 'sub' not in merged
    page = (app.outdir / '_modules/pkg/sub.html').read_text(encoding='utf-8')
    assert '../../sub.html#pkg.sub.shared' in page
    assert '../../api.html#pkg.shared' not in page


@pytest.mark.sphinx(
    'html',
    testroot='basic',
    srcdir='backlinks-no-index',
    confoverrides={
        'extensions': ['sphinx.ext.viewcode'],
        'viewcode_follow_imported_members': False,
    },
)
def test_viewcode_backlink_without_target(app: SphinxTestApp) -> None:
    (app.srcdir / 'index.rst').write_text(
        '.. py:function:: f()\n   :module: pkg\n   :no-index:\n'
    )
    app.connect(
        'viewcode-find-source', lambda *_: ('def f(): pass\n', {'f': ('def', 1, 1)})
    )
    app.build()
    assert '_modules/pkg.html#f' in (app.outdir / 'index.html').read_text(
        encoding='utf-8'
    )
    page = (app.outdir / '_modules/pkg.html').read_text(encoding='utf-8')
    assert 'id="f"' in page
    assert 'class="viewcode-back"' not in page
