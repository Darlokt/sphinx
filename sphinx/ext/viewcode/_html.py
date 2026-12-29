"""Render module pages, source links and the module overview."""

from __future__ import annotations

import operator
import posixpath
from typing import TYPE_CHECKING, cast

from sphinx.ext.viewcode._shared import OUTPUT_DIRNAME, is_supported_builder
from sphinx.locale import _, __
from sphinx.pycode import ModuleAnalyzer
from sphinx.util.display import status_iterator
from sphinx.util.osutil import _last_modified_time

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Any

    from sphinx.application import Sphinx
    from sphinx.builders.html import StandaloneHTMLBuilder
    from sphinx.util._pathlib import _StrPath


def get_module_filename(app: Sphinx, modname: str) -> _StrPath | None:
    """Get module filename for *modname*."""
    events = app.events
    source_info = events.emit_firstresult('viewcode-find-source', modname)
    if source_info:
        return None
    else:
        try:
            filename, _source = ModuleAnalyzer.get_module_source(modname)
            return filename
        except Exception:
            return None


def should_generate_module_page(app: Sphinx, modname: str) -> bool:
    """Check generation of module page is needed."""
    module_filename = get_module_filename(app, modname)
    if module_filename is None:
        # Always (re-)generate module page when module filename is not found.
        return True

    builder = cast('StandaloneHTMLBuilder', app.builder)
    basename = modname.replace('.', '/') + builder.out_suffix
    page_filename = app.outdir / '_modules' / basename

    try:
        if _last_modified_time(module_filename) <= _last_modified_time(page_filename):
            # generation is not needed if the HTML page is newer than module file.
            return False
    except OSError:
        pass

    return True


def collect_pages(app: Sphinx) -> Iterator[tuple[str, dict[str, Any], str]]:
    env = app.env
    if not hasattr(env, '_viewcode_modules'):
        return
    if not is_supported_builder(env._builder_cls, env.config.viewcode_enable_epub):
        return
    highlighter = app.builder.highlighter  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
    urito = app.builder.get_relative_uri

    # Cached analyses without backlinks remain reusable, but need no output pages.
    modules = {
        modname: entry
        for modname, entry in env._viewcode_modules.items()  # ty: ignore[unresolved-attribute]
        if entry and entry[2]
    }
    modnames = set(modules)

    for modname, entry in status_iterator(
        sorted(modules.items()),
        __('highlighting module code... '),
        'blue',
        len(modules),
        app.config.verbosity,
        operator.itemgetter(0),
    ):
        if not should_generate_module_page(app, modname):
            continue

        code, tags, used = entry
        # construct a page name for the highlighted source
        pagename = posixpath.join(OUTPUT_DIRNAME, modname.replace('.', '/'))
        # highlight the source using the builder's highlighter
        if env.config.highlight_language in {'default', 'none'}:
            lexer = env.config.highlight_language
        else:
            lexer = 'python'
        linenos = 'inline' * env.config.viewcode_line_numbers
        highlighted = highlighter.highlight_block(code, lexer, linenos=linenos)
        # split the code into lines
        # Only physical newlines delimit highlighted source lines. Other
        # separators can occur inside string literals and comments.
        lines = highlighted.removesuffix('\n').split('\n')
        # split off wrap markup from the first line of the actual code
        before, after = lines[0].split('<pre>')
        lines[0:1] = [before + '<pre>', after]
        # nothing to do for the last line; it always starts with </pre> anyway
        # now that we have code lines (starting at index 1), insert anchors for
        # the collected tags (HACK: this only works if the tag boundaries are
        # properly nested!)
        max_index = len(lines) - 1
        link_text = _('[docs]')
        for name, targets in used.items():
            _type, start, end = tags[name]
            prefix = f'<div class="viewcode-block" id="{name}">\n'
            # Select a real destination independently of reader merge order.
            target = min(
                ((doc, anchor) for doc, anchor in targets if anchor is not None),
                default=None,
            )
            if target is not None:
                docname, target_id = target
                backlink = urito(pagename, docname) + '#' + target_id
                prefix += (
                    f'<a class="viewcode-back" href="{backlink}">{link_text}</a>\n'
                )
            lines[start] = prefix + lines[start]
            lines[min(end, max_index)] += '</div>\n'

        # try to find parents (for submodules)
        parents = []
        parent = modname
        while '.' in parent:
            parent = parent.rsplit('.', 1)[0]
            if parent in modnames:
                parents.append({
                    'link': urito(
                        pagename,
                        posixpath.join(OUTPUT_DIRNAME, parent.replace('.', '/')),
                    ),
                    'title': parent,
                })
        parents.append({
            'link': urito(pagename, posixpath.join(OUTPUT_DIRNAME, 'index')),
            'title': _('Module code'),
        })
        parents.reverse()
        # putting it all together
        context = {
            'parents': parents,
            'title': modname,
            'body': (_('<h1>Source code for %s</h1>') % modname + '\n'.join(lines)),
        }
        yield pagename, context, 'page.html'

    if not modnames:
        return

    html = ['\n']
    # the stack logic is needed for using nested lists for submodules
    stack = ['']
    for modname in sorted(modnames):
        if modname.startswith(stack[-1]):
            stack.append(modname + '.')
            html.append('<ul>')
        else:
            stack.pop()
            while not modname.startswith(stack[-1]):
                stack.pop()
                html.append('</ul>')
            stack.append(modname + '.')
        relative_uri = urito(
            posixpath.join(OUTPUT_DIRNAME, 'index'),
            posixpath.join(OUTPUT_DIRNAME, modname.replace('.', '/')),
        )
        html.append(f'<li><a href="{relative_uri}">{modname}</a></li>\n')
    html.append('</ul>' * (len(stack) - 1))
    context = {
        'title': _('Overview: module code'),
        'body': (_('<h1>All modules for which code is available</h1>') + ''.join(html)),
    }

    yield posixpath.join(OUTPUT_DIRNAME, 'index'), context, 'page.html'
