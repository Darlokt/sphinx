"""Write changed links to each output and retry failed deliveries."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from sphinx.builders.html import StandaloneHTMLBuilder
from sphinx.ext import viewcode

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx(
    'html',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_targeted_writes(app: SphinxTestApp) -> None:
    assert isinstance(app.builder, StandaloneHTMLBuilder)
    app.builder.search = False
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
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

    _write_api(app, 'No source requests.\n')
    app.build(filenames=[sibling])
    assert 'virtual.html#f' not in page.read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_shared_doctrees(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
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
    confoverrides={'viewcode_follow_imported_members': False},
    tags=['published'],
)
def test_viewcode_targeted_tags(
    app: SphinxTestApp, make_app: Callable[..., SphinxTestApp]
) -> None:
    _write_api(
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
