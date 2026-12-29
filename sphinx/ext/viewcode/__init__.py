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
    """The implementation of a documented Python object.

    :param module: Dotted name of the module containing the implementation.
    :param fullname: Source tag within that module, including any class names.
    """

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
    """Request a source link while reading the current document.

    Attach the node before :event:`doctree-read` finishes. Discarding it
    leaves no request. Supply source through either source event to avoid
    importing the module.

    :param app: Application reading the document.
    :param modname: Dotted module name before URL encoding.
    :param fullname: Name in the module's source tags. Omit it to request
        the whole module, including a module without object tags.
    :param target_id: Existing target in this document for the object's
        backlink. Omit it for a link without a backlink.
    :returns: A pending node to insert into the current doctree.
    :raises sphinx.errors.ExtensionError: If there is no active document,
        the publication plan is final, the module name is invalid,
        the object name is empty or a whole-module link specifies a target.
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
    """Bind a pending source link to the document currently being read."""
    docname = app.env.current_document.docname
    if not docname or docname not in app.env.found_docs or _run(app).plan is not None:
        raise ExtensionError(
            __('Source links must be registered while reading their document')
        )
    return viewcode_anchor(request=request, refdoc=docname)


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


def setup(app: Sphinx) -> ExtensionMetadata:
    """Register viewcode with a Sphinx application.

    :param app: Application loading the extension.
    :returns: The extension version, environment version and parallel read
        support used by Sphinx.
    """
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
