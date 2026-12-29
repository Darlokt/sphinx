"""Explicit links, target visibility and source navigation."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from docutils import nodes

from sphinx import addnodes
from sphinx.errors import ExtensionError
from sphinx.ext import viewcode

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from docutils.nodes import Node

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx('html', freshenv=True)
def test_viewcode_whole_module_provider(app: SphinxTestApp) -> None:
    _write_api(app, 'An example file.\n')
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


def test_viewcode_visible_requests(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: facade\n')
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


def test_viewcode_generated_request_retired(app: SphinxTestApp) -> None:
    available = True

    def generate(app: Sphinx, tree: nodes.document) -> None:
        if app.env.docname == 'zz-api' and available:
            tree += nodes.paragraph('', '', viewcode.make_source_link(app, 'demo'))

    def provide(_app: Sphinx, module: str) -> viewcode.SourceInfo:
        assert available
        assert module == 'demo'
        return viewcode.SourceInfo('example = 1', {})

    _write_api(app, 'Generated content.\n')
    app.connect('doctree-read', generate)
    app.connect('viewcode-find-source-info', provide)
    app.connect('env-get-outdated', lambda *_: ['zz-api'], priority=100)
    app.build()
    assert viewcode.get_source_pages(app) == {'demo': '_modules/demo'}
    available = False
    app.build()
    assert not viewcode.get_source_pages(app)
    assert 'demo.html' not in (app.outdir / 'zz-api.html').read_text()


def test_viewcode_missing_explicit_target(app: SphinxTestApp) -> None:
    _write_api(app, 'Example.\n')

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


def test_viewcode_explicit_target_visibility(
    app: SphinxTestApp, make_app: Callable[..., SphinxTestApp]
) -> None:
    _write_api(app, '.. only:: public\n\n   .. _example-target:\n\n   Example text.\n')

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
        _write_api(app, 'Example.\n')
        app.build()
        assert '_modules/demo.html' in output.read_text()
        _check_source_links(app)
        _write_api(app, 'Removed.\n')
        if targeted:
            app.build(filenames=[app.srcdir / 'zz-api.rst'])
        else:
            app.build()
        assert '_modules/demo.html' not in output.read_text()
    assert not app.warning.getvalue()
