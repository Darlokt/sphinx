"""Match source links to EPUB fragments, navigation and archive members."""

from __future__ import annotations

import subprocess
import sys
from typing import TYPE_CHECKING
from zipfile import ZipFile

import pytest
from docutils import nodes

from sphinx.builders.epub3 import Epub3Builder
from sphinx.ext import viewcode

from tests.test_ext_viewcode._support import (
    _write_api,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sphinx.application import Sphinx
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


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
@pytest.mark.sphinx(Epub3Builder.name, confoverrides=_EPUB_CONFIG)
def test_viewcode_epub_target(app: SphinxTestApp) -> None:
    _write_api(app, 'Example.\n')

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


@pytest.mark.sphinx('epub', confoverrides=_EPUB_CONFIG)
def test_viewcode_epub_delivery(app: SphinxTestApp) -> None:
    _write_api(app, '.. py:function:: f()\n   :module: virtual\n')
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
    _write_api(app, 'No requests.\n')
    check(False)
    check(False)
    assert (app.outdir / module).is_file()
    (app.outdir / module).write_bytes(b'Replacement')
    app.build()
    with ZipFile(app.outdir / 'Probe.epub') as book:
        assert book.read(module) == b'Replacement'
        assert overview not in book.namelist()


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
