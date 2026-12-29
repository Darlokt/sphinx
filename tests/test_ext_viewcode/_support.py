"""Write the last input document and verify generated HTML links."""

from __future__ import annotations

from html.parser import HTMLParser
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

if TYPE_CHECKING:
    from pathlib import Path

    from sphinx.testing.util import SphinxTestApp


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
    """Check the destinations of existing source links and backlinks."""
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


def _write_api(app: SphinxTestApp, body: str) -> None:
    # zz-api sorts last. With two readers the seven documents form three
    # batches, so the final reader may inherit results from a previous merge.
    (app.srcdir / 'zz-api.rst').write_text('API\n===\n\n' + body, encoding='utf8')
