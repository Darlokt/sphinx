"""Virtual module paths, output collisions and reuse of retired destinations."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from docutils import nodes

from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _shared

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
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
