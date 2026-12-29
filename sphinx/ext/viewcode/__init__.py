"""Add links to module code in Python object descriptions."""

from __future__ import annotations

from types import NoneType
from typing import TYPE_CHECKING

import sphinx
from sphinx.ext.viewcode._collect import (
    ViewcodeAnchorTransform,
    _merge_modules,
    _purge_modules,
    doctree_read,
    viewcode_anchor,
)
from sphinx.ext.viewcode._html import collect_pages

if TYPE_CHECKING:
    from sphinx.application import Sphinx
    from sphinx.util.typing import ExtensionMetadata


__all__ = ('setup', 'viewcode_anchor')


def setup(app: Sphinx) -> ExtensionMetadata:
    """Register viewcode with a Sphinx application.

    :param app: Application loading the extension.
    :returns: The extension version, environment version and parallel read
        support used by Sphinx.
    """
    app.add_config_value('viewcode_import', None, '', types=frozenset({NoneType}))
    app.add_config_value('viewcode_enable_epub', False, '', types=frozenset({bool}))
    app.add_config_value(
        'viewcode_follow_imported_members', True, '', types=frozenset({bool})
    )
    app.add_config_value('viewcode_line_numbers', False, 'env', types=frozenset({bool}))
    app.connect('doctree-read', doctree_read)
    app.connect('env-merge-info', _merge_modules)
    app.connect('env-purge-doc', _purge_modules)
    app.connect('html-collect-pages', collect_pages)
    # app.add_config_value(
    #     'viewcode_include_modules', [], 'env', types=frozenset({list, tuple})
    # )
    # app.add_config_value(
    #     'viewcode_exclude_modules', [], 'env', types=frozenset({list, tuple})
    # )
    app.add_event('viewcode-find-source')
    app.add_event('viewcode-follow-imported')
    app.add_post_transform(ViewcodeAnchorTransform)
    return {
        'version': sphinx.__display_version__,
        'env_version': 2,
        'parallel_read_safe': True,
    }
