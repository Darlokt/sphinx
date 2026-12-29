"""Virtual module paths, output collisions and reuse of retired destinations."""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING

import pytest
from docutils import nodes

from sphinx.builders.html import StandaloneHTMLBuilder
from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _shared
from sphinx.util.parallel import parallel_available

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from typing import Any

    from docutils.nodes import Node

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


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


@pytest.mark.sphinx('html', confoverrides={'html_theme': 'classic'})
def test_viewcode_virtual_module_labels(app: SphinxTestApp) -> None:
    _write_api(app, 'Example.\n')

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


@pytest.mark.sphinx('dirhtml')
def test_viewcode_virtual_module_uri(app: SphinxTestApp) -> None:
    _write_api(app, 'Example.\n')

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


@pytest.mark.sphinx('dirhtml', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_directory_html(app: SphinxTestApp) -> None:
    _write_api(app, '.. autoclass:: rewrite_example.Widget\n')
    app.build(force_all=True)
    module = app.outdir / '_modules/rewrite_example/core/index.html'
    assert module.exists()
    _check_source_links(app)
    _write_api(app, 'No requests.\n')
    app.build()
    assert not viewcode.get_source_pages(app)
    assert 'viewcode-link' not in (app.outdir / 'zz-api/index.html').read_text()
    assert module.exists()


@pytest.mark.parametrize('module', ['index', 'sample.index'])
@pytest.mark.sphinx('dirhtml')
def test_viewcode_output_collisions(app: SphinxTestApp, module: str) -> None:
    _write_api(app, 'Explicit source pages.\n')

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
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
    app.connect(
        'viewcode-find-source',
        lambda _app, _module: ('def f(): pass\n', {'f': ('def', 1, 1)}),
    )
    app.build(force_all=True)
    pagename = '_modules/virtual'
    assert isinstance(app.builder, StandaloneHTMLBuilder)
    output = app.builder.get_output_path(pagename)
    assert output.is_file()
    _write_api(app, 'No source requests.\n')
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


@pytest.mark.sphinx(
    'html',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_extra_path_takeover(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
    app.connect(
        'viewcode-find-source', lambda *_: ('def f(): pass\n', {'f': ('def', 1, 1)})
    )
    app.build(force_all=True)
    source = app.outdir / '_modules/virtual.html'
    assert 'id="f"' in source.read_text()
    _write_api(app, 'No requests.\n')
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
