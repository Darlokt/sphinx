"""Render module pages, source links and the module overview."""

from __future__ import annotations

import html
import operator
from typing import TYPE_CHECKING, cast
from urllib.parse import quote

from sphinx.errors import ExtensionError
from sphinx.ext.viewcode._publication import _source_line_count
from sphinx.ext.viewcode._shared import (
    _OVERVIEW_PAGE,
    _module_page,
    _run,
)
from sphinx.highlighting import _highlight_source_html
from sphinx.locale import _, __
from sphinx.util.display import status_iterator

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from typing import Any

    from sphinx.application import Sphinx
    from sphinx.builders.html import StandaloneHTMLBuilder
    from sphinx.ext.viewcode._shared import (
        _Page,
        _Snapshot,
    )


def get_source_pages(app: Sphinx) -> dict[str, str]:
    """Return the source pages planned for the current build.

    Call from :event:`write-started` or later. The files need not exist yet.

    :param app: Application whose current output is being queried.
    :returns: A new dictionary mapping module names to logical page names,
        ordered by module name. Unsupported builders return an empty dictionary.
    :raises sphinx.errors.ExtensionError: If called before the plan is final.
    """
    run = _run(app)
    if run.plan is None:
        raise ExtensionError(__('Viewcode source pages have not been finalized'))
    return {name: _module_page(name) for name in sorted(run.plan.pages)}


def _highlight_source(app: Sphinx, snapshot: _Snapshot) -> str:
    """Highlight the complete source before inserting page-specific links."""
    language = snapshot.lexer or (
        app.config.highlight_language
        if app.config.highlight_language in {'default', 'none'}
        else 'python'
    )
    builder = cast('StandaloneHTMLBuilder', app.builder)
    return _highlight_source_html(
        builder.highlighter,
        snapshot.code,
        language,
        opts=app.config.highlight_options.get(language, {}),
        linenos=app.config.viewcode_line_numbers,
    )


def _decorate_source(app: Sphinx, module: str, page: _Page, highlighted: str) -> str:
    """Wrap selected ranges in source anchors and insert their backlinks."""
    before, opening, rest = highlighted.partition('<pre>')
    body, closing, after = rest.rpartition('</pre>')
    lines = body.removesuffix('\n').split('\n')
    if (
        not opening
        or not closing
        or len(lines) != _source_line_count(page.snapshot.code)
    ):
        builder = cast('StandaloneHTMLBuilder', app.builder)
        raise ExtensionError(
            __(
                'Viewcode highlighter %s for %r did not preserve source lines '
                'in a preformatted block'
            )
            % (type(builder.highlighter).__qualname__, module)
        )

    openings: dict[int, list[str]] = {}
    closings: dict[int, int] = {}
    for name, (_kind, start, end) in page.tags.items():
        openings.setdefault(start, []).append(name)
        closings[end] = closings.get(end, 0) + 1

    pagename = _module_page(module)
    uris: dict[str, str] = {}
    for line in range(1, len(lines) + 1):
        prefix = ''
        for name in openings.get(line, ()):
            prefix += (
                f'<div class="viewcode-block" id="{html.escape(name, quote=True)}">\n'
            )
            if name in page.backlinks:
                docname, target = page.backlinks[name]
                if docname not in uris:
                    uris[docname] = app.builder.get_relative_uri(pagename, docname)
                target = app.builder._document_fragment(docname, target)
                uri = uris[docname] + '#' + quote(target)
                prefix += (
                    f'<a class="viewcode-back" href="{html.escape(uri, quote=True)}">'
                    f'{_("[docs]")}</a>\n'
                )
        lines[line - 1] = prefix + lines[line - 1] + '</div>\n' * closings.get(line, 0)

    return '\n'.join([before + opening, *lines, closing + after.rstrip('\n')])


def _module_index(app: Sphinx, modules: Mapping[str, str]) -> str:
    """Nest each module under its nearest published ancestor."""
    children: dict[str, list[str]] = {'': []}
    for name in modules:
        parent = name.rpartition('.')[0]
        while parent and parent not in modules:
            parent = parent.rpartition('.')[0]
        children.setdefault(parent, []).append(name)

    def render(parent: str) -> str:
        """Render the immediate children and their nested module lists."""
        result = ['<ul>']
        for name in children.get(parent, []):
            uri = app.builder.get_relative_uri(_OVERVIEW_PAGE, modules[name])
            result.append(
                f'<li><a href="{html.escape(uri, quote=True)}">{html.escape(name)}</a>'
            )
            if name in children:
                result.append(render(name))
            result.append('</li>')
        result.append('</ul>')
        return ''.join(result)

    return render('')


def collect_pages(app: Sphinx) -> Iterator[tuple[str, dict[str, Any], str]]:
    """Yield the selected source pages and their overview in module name order."""
    modules = get_source_pages(app)
    run = _run(app)
    plan = run.plan
    assert plan is not None

    for module, pagename in status_iterator(
        modules.items(),
        __('highlighting module code... '),
        'blue',
        len(modules),
        app.config.verbosity,
        operator.itemgetter(0),
    ):
        parents = []
        parent = module.rpartition('.')[0]
        while parent:
            if parent in modules:
                parents.append({
                    'link': app.builder.get_relative_uri(pagename, modules[parent]),
                    'title': html.escape(parent),
                })
            parent = parent.rpartition('.')[0]
        parents.append({
            'link': app.builder.get_relative_uri(pagename, _OVERVIEW_PAGE),
            'title': _('Module code'),
        })
        parents.reverse()

        page = plan.pages[module]
        title = html.escape(module)
        highlighted = _highlight_source(app, page.snapshot)
        body = _('<h1>Source code for %s</h1>') % title
        body += _decorate_source(app, module, page, highlighted)
        yield (
            pagename,
            {
                'parents': parents,
                'html_exclusive_page': True,
                'epub_current_build_only': True,
                'title': title,
                'body': body,
            },
            'page.html',
        )

    if modules:
        yield (
            _OVERVIEW_PAGE,
            {
                'title': _('Overview: module code'),
                'html_exclusive_page': True,
                'epub_current_build_only': True,
                'body': _('<h1>All modules for which code is available</h1>')
                + _module_index(app, modules),
            },
            'page.html',
        )
