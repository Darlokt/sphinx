"""Write changed links to each output and retry failed deliveries."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from sphinx.builders.html import StandaloneHTMLBuilder
from sphinx.errors import ExtensionError
from sphinx.ext import viewcode
from sphinx.ext.viewcode import _output
from sphinx.util import logging
from sphinx.util.parallel import parallel_available

from tests.test_ext_viewcode._support import (
    _check_source_links,
    _write_api,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any

    from docutils import nodes

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx('html', freshenv=True)
@pytest.mark.usefixtures('rollback_sysmodules')
def test_viewcode_failed_module_write_keeps_owner_pending(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_api(app, '.. autoclass:: rewrite_example.Widget\n')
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
    assert _output._read_links(_output._links_path(app)) == {'zz-api': ''}
    assert 'test write failure' in app.warning.getvalue()
    assert not (app.outdir / '.sphinx-viewcode.json').exists()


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
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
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

    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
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
    assert _output._read_links(path) is None
    if bad_data is None:
        path.mkdir()
    else:
        path.write_text(bad_data, encoding='utf8')
    with pytest.raises(ExtensionError, match='viewcode link record'):
        _output._read_links(path)


@pytest.mark.parametrize('fail_on', [1, 2], ids=['before-output', 'confirm-delivery'])
def test_viewcode_link_record_failure(
    app: SphinxTestApp, monkeypatch: pytest.MonkeyPatch, fail_on: int
) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: public\n')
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
    record = _output._links_path(app)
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
    assert writes == fail_on

    member = 'f'
    app.build(filenames=[sibling])
    assert 'virtual.html#f' in owner.read_text()
    _check_source_links(app)


@pytest.mark.sphinx(
    'html',
    confoverrides={'viewcode_follow_imported_members': False},
)
def test_viewcode_targeted_recovery(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
    tags = {'f': ('def', 1, 1)}
    app.connect('viewcode-find-source', lambda *_: ('def f(): pass\n', tags))
    app.build(force_all=True)
    sibling = app.srcdir / 'filler-1.rst'
    owner = app.outdir / 'zz-api.html'
    owner.unlink()
    app.build(filenames=[sibling])
    assert 'virtual.html#f' in owner.read_text()
    _output._links_path(app).unlink()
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
