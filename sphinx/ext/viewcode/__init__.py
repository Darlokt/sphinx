"""Add links to highlighted source and back to Python object descriptions.

Each document owns its source requests. Readers resolve those requests and
cache module snapshots. After merging the readers' results, viewcode selects
the visible links and pages for this build. The post-transform and the page
collector both use that plan.
"""

from __future__ import annotations

# SourceInfo annotations must resolve at runtime for providers and autodoc.
import os  # ruff: ignore[typing-only-standard-library-import]
from collections.abc import Mapping  # ruff: ignore[typing-only-standard-library-import]
from dataclasses import dataclass
from types import NoneType
from typing import TYPE_CHECKING, Literal

from docutils.nodes import Element

import sphinx
from sphinx.errors import ExtensionError
from sphinx.ext.viewcode._shared import _module_page, _plain_string, _Request, _run
from sphinx.locale import __

if TYPE_CHECKING:
    from sphinx.application import Sphinx
    from sphinx.util.typing import ExtensionMetadata


__all__ = (
    'SourceInfo',
    'SourceLocation',
    'SourceTag',
    'get_source_pages',
    'make_source_link',
    'setup',
    'viewcode_anchor',
)


type SourceTag = tuple[Literal['class', 'def', 'other'], int, int]


@dataclass(frozen=True, slots=True)
class SourceInfo:
    """A complete module source snapshot supplied by an extension.

    :param code: Complete, decoded source text.
    :param tags: Mapping of source names to :py:type:`SourceTag` tuples.
        Viewcode copies the mapping when accepting the snapshot.
    :param filename: Optional dependency, absolute or relative to the
        documentation source directory.
    :param lexer: Optional lexer registered with Sphinx or Pygments.
    """

    code: str
    tags: Mapping[str, SourceTag]
    filename: str | os.PathLike[str] | None = None
    lexer: str | None = None


@dataclass(frozen=True, slots=True)
class SourceLocation:
    """The module and source-tag name implementing a documented object."""

    module: str
    fullname: str


class viewcode_anchor(Element):
    """A pending source link, converted or removed during post-transforms."""


def make_source_link(
    app: Sphinx,
    modname: str,
    fullname: str | None = None,
    *,
    target_id: str | None = None,
) -> Element:
    """Return a pending source link for the current document.

    Insert the node into that document before :event:`doctree-read` finishes.
    Discarding the node leaves no request. Pass ``fullname=None`` to request
    the entire module, including modules without object tags. For object
    links, ``target_id`` identifies an existing documentation target.
    Provide source through either source event to avoid importing the module.
    """
    _module_page(modname)
    if fullname is not None and not fullname:
        raise ExtensionError(__('A viewcode object name must not be empty'))
    if fullname is None and target_id is not None:
        raise ExtensionError(
            __('A whole-module viewcode request cannot have an object target')
        )
    return _pending_link(
        app,
        _Request(
            _plain_string(modname),
            _plain_string(fullname) if fullname is not None else None,
            _plain_string(target_id) if target_id is not None else None,
            explicit=True,
        ),
    )


def _pending_link(app: Sphinx, request: _Request) -> viewcode_anchor:
    docname = app.env.current_document.docname
    if not docname or docname not in app.env.found_docs or _run(app).plan is not None:
        raise ExtensionError(
            __('Source links must be registered while reading their document')
        )
    return viewcode_anchor(request=request, refdoc=docname)


def get_source_pages(app: Sphinx) -> dict[str, str]:
    """Return the module names and logical pages planned for this build.

    Call from :event:`write-started` or a later event. The returned dictionary
    is ordered by module name and independent of viewcode's state. Files need
    not yet exist. Unsupported builders return an empty dictionary.

    :raises sphinx.errors.ExtensionError: If called before finalization.
    """
    run = _run(app)
    if run.plan is None:
        raise ExtensionError(__('Viewcode source pages have not been finalized'))
    return {name: _module_page(name) for name in sorted(run.plan.pages)}


def setup(app: Sphinx) -> ExtensionMetadata:
    from sphinx.ext.viewcode._collect import (
        ViewcodeAnchorTransform,
        _CollectSourceLinks,
        doctree_read,
        env_before_read_docs,
        env_get_outdated,
        env_merge_info,
        env_purge_doc,
        env_updated,
    )
    from sphinx.ext.viewcode._html import collect_pages
    from sphinx.ext.viewcode._output import build_finished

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
    app.connect('build-finished', build_finished, priority=999)
    app.add_event('viewcode-find-source')
    app.add_event('viewcode-follow-imported')
    app.add_event('viewcode-find-source-info')
    app.add_event('viewcode-resolve-source')
    app.add_transform(_CollectSourceLinks)
    app.add_post_transform(ViewcodeAnchorTransform)
    return {
        'version': sphinx.__display_version__,
        'env_version': 8,
        'parallel_read_safe': True,
    }
