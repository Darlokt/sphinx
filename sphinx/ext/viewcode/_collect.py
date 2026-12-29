"""Collect document requests, merge reader results and finalize source links."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from docutils import nodes

from sphinx import addnodes
from sphinx.errors import ExtensionError
from sphinx.ext.viewcode import _pending_link, viewcode_anchor
from sphinx.ext.viewcode._output import _check_output_paths, _schedule_link_writes
from sphinx.ext.viewcode._publication import _build_publication_plan
from sphinx.ext.viewcode._shared import (
    _OVERVIEW_PAGE,
    _module_page,
    _PublicationPlan,
    _Request,
    _Run,
    _run,
    _state,
    is_supported_builder,
)
from sphinx.ext.viewcode._source import _acquire, _resolve
from sphinx.locale import _, __
from sphinx.transforms import SphinxTransform
from sphinx.transforms.post_transforms import SphinxPostTransform
from sphinx.util import logging
from sphinx.util.nodes import make_refnode, traverse_parent

if TYPE_CHECKING:
    from collections.abc import Set
    from typing import Any

    from docutils.nodes import Element, Node

    from sphinx.application import Sphinx
    from sphinx.environment import BuildEnvironment
    from sphinx.ext.viewcode._shared import (
        _Resolved,
        _Snapshot,
        _SourceKey,
        _State,
    )

logger = logging.getLogger(__name__)


def _conditions(node: Element) -> tuple[str, ...]:
    """Capture the enclosing only expressions for evaluation at publication time."""
    return tuple(parent['expr'] for parent in traverse_parent(node, addnodes.only))


def doctree_read(app: Sphinx, doctree: Node) -> None:
    """Attach a pending source link to each distinct Python signature."""
    for objnode in doctree.findall(addnodes.desc):
        if objnode.get('domain') != 'py':
            continue
        signatures = [
            node for node in objnode if isinstance(node, addnodes.desc_signature)
        ]
        fallback_target_id = next(
            (node['ids'][0] for node in signatures if node.get('ids')), None
        )

        names: set[tuple[str, str]] = set()
        for node in signatures:
            module, name = node.get('module'), node.get('fullname')
            if not module or not name or (module, name) in names:
                continue
            names.add((module, name))
            target_id = node['ids'][0] if node.get('ids') else fallback_target_id
            node += _pending_link(app, _Request(module, name, target_id))


class _CollectSourceLinks(SphinxTransform):
    """Collect attached links after all doctree-read handlers have run."""

    # DoctreeReadEvent (880) lets extensions attach or discard pending nodes.
    default_priority = 881

    def apply(self, **kwargs: Any) -> None:
        """Record attached requests and the dependencies of their implementations."""
        env = self.env
        for node in self.document.findall(viewcode_anchor):
            request: _Request | None = node.get('request')
            if request is None:
                continue

            docname = node['refdoc']
            target = (
                self.document.ids.get(request.target_id) if request.target_id else None
            )
            if request.explicit and request.target_id is not None and target is None:
                logger.warning(
                    __('Unknown viewcode documentation target %r, omitting backlink'),
                    request.target_id,
                    location=docname,
                    type='viewcode',
                    subtype='target',
                )
                request = request._replace(target_id=None)

            request = request._replace(
                conditions=_conditions(node),
                target_conditions=_conditions(target) if target is not None else (),
            )
            node['request'] = request
            _state(env).requests.setdefault(docname, set()).add(request)

            binding = _resolve(env._app, request)
            if binding is not None:
                snapshot = _acquire(env._app, binding.module)
                _note_dependencies(env, docname, binding, snapshot)


def _note_dependencies(
    env: BuildEnvironment, docname: str, binding: _Resolved, snapshot: _Snapshot | None
) -> None:
    """Track the files used to resolve the object and read its source."""
    dependencies = env.dependencies.setdefault(docname, set())
    for filename in binding.dependencies:
        if filename not in dependencies:
            env.note_dependency(filename, docname=docname)
    if (
        snapshot is not None
        and snapshot.filename is not None
        and snapshot.filename not in dependencies
    ):
        env.note_dependency(snapshot.filename, docname=docname)


def env_get_outdated(
    app: Sphinx,
    env: BuildEnvironment,
    added: Set[str],
    changed: Set[str],
    removed: Set[str],
) -> list[str]:
    """Start a new build while retaining saved requests for the read phase."""
    state = _state(env)
    state.fresh.clear()
    state.fresh_bindings.clear()
    app.__dict__['_viewcode_run'] = _Run()
    return []


def env_before_read_docs(
    app: Sphinx, env: BuildEnvironment, docnames: list[str]
) -> None:
    """Check retained requests and schedule owners whose inputs changed.

    Skip documents already scheduled for reading. Their new doctrees may
    drop requests for source that no longer exists.
    """
    state, run = _state(env), _run(app)
    previous = state.sources.copy()
    previous_bindings = state.bindings.copy()
    scheduled = set(docnames)
    outdated: set[str] = set()
    changed_sources: dict[str, bool] = {}

    for docname, requests in state.requests.items():
        if requests:
            run.previous_owners.add(docname)
        if docname in scheduled:
            run.pending_rereads.add(docname)
            continue
        for request in requests:
            binding = _resolve(app, request)
            if binding != previous_bindings.get(request.source_key):
                outdated.add(docname)
            if binding is None:
                continue

            module = binding.module
            if module not in changed_sources:
                snapshot = _acquire(app, module)
                changed_sources[module] = snapshot != previous.get(module)
            _note_dependencies(env, docname, binding, state.sources[module])
            if changed_sources[module]:
                outdated.add(docname)

    run.pending_rereads.update(outdated)
    docnames.extend(sorted(outdated))


def env_purge_doc(app: Sphinx, env: BuildEnvironment, docname: str) -> None:
    """Remove the old requests when a document is deleted or reread."""
    _run(app).pending_rereads.discard(docname)
    _state(env).requests.pop(docname, None)


def env_merge_info(
    app: Sphinx, env: BuildEnvironment, docnames: Set[str], other: BuildEnvironment
) -> None:
    """Merge only the document owners assigned to this reader batch.

    Record conflicts for reporting after the workers have joined.
    """
    run = _run(app)
    state, incoming = _state(env), _state(other)
    modules: set[str] = set()
    keys: set[_SourceKey] = set()

    for docname in docnames:
        requests = incoming.requests.get(docname)
        if not requests:
            state.requests.pop(docname, None)
            continue
        state.requests[docname] = set(requests)
        keys.update(request.source_key for request in requests)

    for key in keys:
        # Use only bindings for this batch's requests. A worker can also
        # inherit results merged from earlier batches.
        assert key in incoming.fresh_bindings
        binding = incoming.bindings[key]
        if key in state.fresh_bindings and state.bindings[key] != binding:
            run.binding_conflicts.add(key)
        else:
            state.bindings[key] = binding
        state.fresh_bindings.add(key)
        if binding is not None:
            modules.add(binding.module)

    for module in modules & incoming.fresh:
        snapshot = incoming.sources[module]
        if module not in state.fresh or state.sources[module] is None:
            state.sources[module] = snapshot
        elif snapshot is not None and snapshot != state.sources[module]:
            # Report after all workers have joined, rather than raising from
            # a parallel task's result callback during process cleanup.
            run.conflicts.add(module)
        state.fresh.add(module)


def _check_conflicts(run: _Run) -> None:
    """Report incompatible bindings or source snapshots from parallel readers."""
    if run.binding_conflicts:
        raise ExtensionError(
            __('Conflicting viewcode source bindings in one build: %s')
            % ', '.join(
                sorted(
                    f'{module}.{fullname}' if fullname is not None else module
                    for module, fullname, _explicit in run.binding_conflicts
                )
            )
        )
    if run.conflicts:
        raise ExtensionError(
            __('Conflicting viewcode source snapshots in one build: %s')
            % ', '.join(sorted(run.conflicts))
        )


def _refresh_cancelled_reads(app: Sphinx, state: _State, run: _Run) -> None:
    """Refresh requests whose saved doctrees survived a cancelled reread."""
    for docname in sorted(run.pending_rereads):
        for request in state.requests.get(docname, ()):
            binding = _resolve(app, request)
            if binding is not None:
                snapshot = _acquire(app, binding.module)
                _note_dependencies(app.env, docname, binding, snapshot)


def _prune_state(state: _State) -> None:
    """Keep analysis reachable from any request, including currently hidden ones."""
    keys = {
        request.source_key
        for requests in state.requests.values()
        for request in requests
    }
    assert keys <= state.fresh_bindings
    state.bindings = {key: state.bindings[key] for key in keys}
    state.fresh_bindings = keys
    modules = {
        binding.module for binding in state.bindings.values() if binding is not None
    }
    assert modules <= state.fresh
    state.sources = {module: state.sources[module] for module in modules}
    state.fresh = modules


def env_updated(app: Sphinx, env: BuildEnvironment) -> list[str]:
    """Finalize links and pages after merging readers and return owners to write."""
    from sphinx.builders.html import StandaloneHTMLBuilder

    state, run = _state(env), _run(app)
    _check_conflicts(run)
    _refresh_cancelled_reads(app, state, run)
    _prune_state(state)

    if is_supported_builder(env._builder_cls, app.config.viewcode_enable_epub):
        plan = _build_publication_plan(state, app.tags)
    else:
        plan = _PublicationPlan({}, {})
    run.plan = plan

    writes = run.pending_rereads.copy()
    # Even when EPUB source pages are disabled, old links may need removal.
    if isinstance(app.builder, StandaloneHTMLBuilder) and is_supported_builder(
        env._builder_cls, viewcode_enable_epub=True
    ):
        if plan.pages:
            planned = {_module_page(name) for name in plan.pages}
            _check_output_paths(app.builder, planned | {_OVERVIEW_PAGE})
        writes.update(_schedule_link_writes(app, app.builder, run, plan))
    return sorted(writes)


class ViewcodeAnchorTransform(SphinxPostTransform):
    """Resolve pending requests against the finalized publication plan."""

    default_priority = 100

    def run(self, **kwargs: Any) -> None:
        """Replace planned anchors with links and discard unresolved anchors."""
        plan = _run(self.env._app).plan
        links = plan.links if plan is not None else {}
        for node in list(self.document.findall(viewcode_anchor)):
            request = node.get('request')
            link = links.get((node['refdoc'], request)) if request is not None else None
            if link is None:
                node.parent.remove(node)
                continue

            page, fragment = link
            inline = nodes.inline('', _('[source]'), classes=['viewcode-link'])
            refnode = make_refnode(
                self.env._app.builder, node['refdoc'], page, quote(fragment), inline
            )
            node.replace_self(refnode)
