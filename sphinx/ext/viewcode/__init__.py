"""Add links to highlighted source and back to Python object descriptions.

Each document owns its source requests. Readers resolve those requests and
cache module snapshots. After merging the readers' results, viewcode selects
the visible links and pages for this build. The post-transform and the page
collector both use that plan.
"""

from __future__ import annotations

from types import NoneType
from typing import TYPE_CHECKING

import sphinx
from sphinx.ext.viewcode._collect import (
    ViewcodeAnchorTransform,
    _CollectSourceLinks,
    doctree_read,
    env_before_read_docs,
    env_get_outdated,
    env_merge_info,
    env_purge_doc,
    env_updated,
    viewcode_anchor,
)
from sphinx.ext.viewcode._html import collect_pages, get_source_pages

if TYPE_CHECKING:
    from sphinx.application import Sphinx
    from sphinx.util.typing import ExtensionMetadata


__all__ = ('get_source_pages', 'setup', 'viewcode_anchor')


def setup(app: Sphinx) -> ExtensionMetadata:
    """Register viewcode with a Sphinx application.

    :param app: Application loading the extension.
    :returns: The extension version, environment version and parallel read
        support used by Sphinx.
    """
    app.add_config_value('viewcode_import', None, '', types=frozenset({NoneType}))
    app.add_config_value('viewcode_enable_epub', False, 'epub', types=frozenset({bool}))
    app.add_config_value(
        'viewcode_follow_imported_members', True, 'env', types=frozenset({bool})
    )
    app.add_config_value(
        'viewcode_line_numbers', False, 'html', types=frozenset({bool})
    )
    app.connect('env-get-outdated', env_get_outdated)
    app.connect('env-before-read-docs', env_before_read_docs)
    app.connect('doctree-read', doctree_read)
    app.connect('env-merge-info', env_merge_info)
    app.connect('env-purge-doc', env_purge_doc)
    app.connect('env-updated', env_updated, priority=999)
    app.connect('html-collect-pages', collect_pages)
    app.add_event('viewcode-find-source')
    app.add_event('viewcode-follow-imported')
    app.add_transform(_CollectSourceLinks)
    app.add_post_transform(ViewcodeAnchorTransform)
    return {
        'version': sphinx.__display_version__,
        'env_version': 8,
        'parallel_read_safe': True,
    }
