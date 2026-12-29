"""Select visible source occurrences, validate ranges and choose backlinks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from jinja2 import TemplateSyntaxError

from sphinx.errors import ExtensionError
from sphinx.ext.viewcode import SourceTag
from sphinx.ext.viewcode._shared import (
    _OVERVIEW_PAGE,
    _module_page,
    _Page,
    _PublicationPlan,
    _source_error,
)
from sphinx.locale import __

if TYPE_CHECKING:
    from collections.abc import Mapping

    from sphinx.ext.viewcode._shared import (
        _Reference,
        _Resolved,
        _Snapshot,
        _State,
    )
    from sphinx.util.tags import Tags


type _Definition = tuple[str, SourceTag]


def _visible(tags: Tags, conditions: tuple[str, ...]) -> bool:
    """Check enclosing only conditions using the current builder tags."""
    for expr in conditions:
        try:
            if not tags.eval_condition(expr):
                return False
        except (TemplateSyntaxError, TypeError, ValueError):
            # OnlyNodeTransform keeps malformed conditions and reports them
            # with their original source location when resolving the doctree.
            continue
    return True


def _select_definition(binding: _Resolved, snapshot: _Snapshot) -> _Definition | None:
    """Match a binding to a Python occurrence or a provider-supplied tag."""
    name = binding.fullname
    if name is None:
        return None
    tag: SourceTag | None
    if snapshot.definitions is not None:
        tag = snapshot.definitions.find(
            name,
            first_line=binding.first_line,
            accessor=binding.accessor,
            kind=binding.kind,
        )
    else:
        # Providers can key a definition by its documented alias even when
        # Python identifies the implementation under a different name.
        if (
            binding.provider_alias is not None
            and binding.provider_alias in snapshot.tags
        ):
            name = binding.provider_alias
        tag = snapshot.tags.get(name)
    return (name, tag) if tag is not None else None


def _source_line_count(code: str) -> int:
    """Count physical lines after normalizing CRLF and CR line endings."""
    # Pygments normalizes CRLF and CR. Other separators, such as a form
    # feed in a comment, are part of the line and must survive decoration.
    code = code.replace('\r\n', '\n').replace('\r', '\n')
    return code.removesuffix('\n').count('\n') + 1


def _validated_ranges(
    module: str, code: str, tags: Mapping[str, SourceTag]
) -> dict[str, SourceTag]:
    """Clip selected ranges to the file and order enclosing blocks before children."""
    line_count = _source_line_count(code)
    ranges: dict[str, SourceTag] = {}
    stack: list[int] = []

    def source_order(item: _Definition) -> tuple[int, int, str]:
        """Open enclosing ranges first when several start on the same line."""
        name, (_, start, end) = item
        return start, -min(end, line_count), name

    for name, tag in sorted(tags.items(), key=source_order):
        kind, start, end = tag
        if not 1 <= start <= min(end, line_count):
            raise _source_error(
                module, __('invalid source range for %r: %r') % (name, tag)
            )
        end = min(end, line_count)
        while stack and start > stack[-1]:
            stack.pop()
        if stack and end > stack[-1]:
            raise _source_error(module, __('crossing source ranges at %r') % name)
        stack.append(end)
        ranges[name] = kind, start, end
    return ranges


def _build_publication_plan(state: _State, tags: Tags) -> _PublicationPlan:
    """Select visible definitions, their fragments and one backlink per occurrence."""
    pages: dict[str, _Page] = {}
    links: dict[_Reference, tuple[str, str]] = {}
    occurrences: dict[str, dict[_Definition, list[_Reference]]] = {}

    for docname, requests in state.requests.items():
        for request in requests:
            binding = state.bindings[request.source_key]
            if binding is None or not _visible(tags, request.conditions):
                continue
            snapshot = state.sources[binding.module]
            if snapshot is None:
                continue
            if binding.fullname is None:
                pages.setdefault(binding.module, _Page(snapshot))
                links[docname, request] = _module_page(binding.module), ''
            elif (definition := _select_definition(binding, snapshot)) is not None:
                by_definition = occurrences.setdefault(binding.module, {})
                by_definition.setdefault(definition, []).append((docname, request))

    for module, definitions in sorted(occurrences.items()):
        snapshot = state.sources[module]
        assert snapshot is not None
        page = pages.setdefault(module, _Page(snapshot))
        # Generated fragments must not take the ID of an unpublished definition.
        reserved = set(snapshot.tags)
        for (name, tag), references in sorted(definitions.items()):
            if snapshot.tags.get(name) == tag:
                anchor = name
            else:
                base = f'{name}-L{tag[1]}'
                anchor = base
                serial = 2
                while anchor in reserved:
                    anchor = f'{base}-{serial}'
                    serial += 1
            reserved.add(anchor)
            page.tags[anchor] = tag

            targets = [
                (doc, request.target_id)
                for doc, request in references
                if request.target_id is not None
                and _visible(tags, request.target_conditions)
            ]
            if targets:
                page.backlinks[anchor] = min(targets)
            for docname, request in references:
                links[docname, request] = _module_page(module), anchor

    for module in sorted(pages):
        page = pages[module]
        if page.tags:
            page.tags = _validated_ranges(module, page.snapshot.code, page.tags)
        if _module_page(module) == _OVERVIEW_PAGE:
            raise ExtensionError(
                __('Viewcode output collision with the module overview')
            )
    return _PublicationPlan(pages, links)
