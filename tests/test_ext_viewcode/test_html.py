"""Render source pages and validate selected source ranges."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.sphinx(
    'html',
    testroot='basic',
    srcdir='viewcode-physical-lines',
    confoverrides={
        'extensions': ['sphinx.ext.viewcode'],
        'viewcode_follow_imported_members': False,
        'viewcode_line_numbers': True,
    },
)
def test_viewcode_physical_lines(app: SphinxTestApp) -> None:
    (app.srcdir / 'index.rst').write_text('.. py:function:: f()\n   :module: virtual\n')
    code = 'a = "foo\u2028bar"\n# before\fafter\ndef f(): pass\n'
    app.connect('viewcode-find-source', lambda *_: (code, {'f': ('def', 3, 3)}))
    app.build()
    source = (app.outdir / '_modules/virtual.html').read_text(encoding='utf-8')
    before, block = source.split('<div class="viewcode-block" id="f">')
    assert 'foo\u2028bar' in before
    assert 'before\fafter' in before
    assert 'def f(): pass' in re.sub('<[^>]+>', '', block.partition('</div>')[0])
