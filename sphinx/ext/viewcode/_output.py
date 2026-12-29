"""Check output destinations before writing module pages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sphinx.errors import ExtensionError
from sphinx.locale import __

if TYPE_CHECKING:
    from sphinx.builders.html import StandaloneHTMLBuilder


def _check_output_paths(builder: StandaloneHTMLBuilder, planned: set[str]) -> None:
    """Reject source pages that would overwrite another planned output file."""
    paths = {
        builder.get_output_path(name).resolve(): name
        for name in builder.env.found_docs | builder.config.html_additional_pages.keys()
    }
    for pagename in sorted(planned):
        path = builder.get_output_path(pagename).resolve()
        if path in paths:
            raise ExtensionError(
                __('Viewcode output collision between %r and %r')
                % (paths[path], pagename)
            )
        paths[path] = pagename
