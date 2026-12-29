"""Collect document requests, merge reader results and finalize source links."""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING
from urllib.parse import quote

from docutils import nodes
from docutils.nodes import Element

from sphinx import addnodes
from sphinx.errors import ExtensionError
from sphinx.ext.viewcode._shared import (
    OUTPUT_DIRNAME,
    _Run,
    _run,
    _state,
    is_supported_builder,
)
from sphinx.ext.viewcode._source import (
    SourceInfo,
    _acquire,
    _normalize,
    _resolve,
    _runtime_location,
)
from sphinx.locale import _, __
from sphinx.pycode import ModuleAnalyzer
from sphinx.transforms.post_transforms import SphinxPostTransform
from sphinx.util.nodes import make_refnode

if TYPE_CHECKING:
    from collections.abc import Set
    from pathlib import Path
    from typing import Any

    from docutils.nodes import Node

    from sphinx.application import Sphinx
    from sphinx.environment import BuildEnvironment
    from sphinx.ext.viewcode._shared import (
        _Resolved,
        _Snapshot,
        _SourceKey,
        _State,
    )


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


class viewcode_anchor(Element):
    """Node for viewcode anchors.

    This node will be processed in the resolving phase.
    For viewcode supported builders, they will be all converted to the anchors.
    For not supported builders, they will be removed.
    """


def doctree_read(app: Sphinx, doctree: Node) -> None:
    env = app.env
    events = app.events
    paths: dict[str, Path] = {}
    if not hasattr(env, '_viewcode_modules'):
        env._viewcode_modules = {}  # type: ignore[attr-defined]

    def has_tag(modname: str, fullname: str, target_id: str | None) -> bool:
        entry = env._viewcode_modules.get(modname, None)  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
        if entry is False:
            return False

        code_tags = events.emit_firstresult('viewcode-find-source', modname)
        if code_tags is None:
            try:
                analyzer = ModuleAnalyzer.for_module(modname)
                analyzer.find_tags()
            except Exception:
                env._viewcode_modules[modname] = False  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
                return False

            code = analyzer.code
            tags = analyzer.tags
        else:
            snapshot = _normalize(app.srcdir, modname, SourceInfo(*code_tags))
            code, tags = snapshot.code, snapshot.tags

        if entry is None or entry[0] != code:
            entry = code, tags, {}
            env._viewcode_modules[modname] = entry  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
        _, tags, used = entry
        if fullname in tags:
            # Two objects in one module can be documented under different
            # imports. Each target belongs to the page that supplied it.
            used.setdefault(fullname, set()).add((
                env.current_document.docname,
                target_id,
            ))
            return True

        return False

    for objnode in list(doctree.findall(addnodes.desc)):
        if objnode.get('domain') != 'py':
            continue
        signatures = [
            node for node in objnode if isinstance(node, addnodes.desc_signature)
        ]
        fallback_id = next(
            (node['ids'][0] for node in signatures if node.get('ids')), None
        )
        names: set[str] = set()
        for signode in signatures:
            modname = signode.get('module')
            fullname = signode.get('fullname')
            if env.config.viewcode_follow_imported_members:
                new_modname = events.emit_firstresult(
                    'viewcode-follow-imported', modname, fullname
                )
                if not new_modname and modname and fullname:
                    location = _runtime_location(modname, fullname, paths)
                    new_modname = location.module if location else None
                modname = new_modname
            if not modname:
                continue
            target_id = signode['ids'][0] if signode.get('ids') else fallback_id
            if not has_tag(modname, fullname, target_id):
                continue
            if fullname in names:
                # only one link per name, please
                continue
            names.add(fullname)
            pagename = posixpath.join(OUTPUT_DIRNAME, modname.replace('.', '/'))
            signode += viewcode_anchor(
                reftarget=pagename, refid=fullname, refdoc=env.current_document.docname
            )


def _merge_modules(
    app: Sphinx, env: BuildEnvironment, docnames: Set[str], other: BuildEnvironment
) -> None:
    if not hasattr(other, '_viewcode_modules'):
        return
    # create a _viewcode_modules dict on the main environment
    if not hasattr(env, '_viewcode_modules'):
        env._viewcode_modules = {}  # type: ignore[attr-defined]
    # now merge in the information from the subprocess
    for modname, entry in other._viewcode_modules.items():  # ty: ignore[unresolved-attribute]
        if modname not in env._viewcode_modules:  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
            env._viewcode_modules[modname] = entry  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
        else:
            if env._viewcode_modules[modname]:  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
                used = env._viewcode_modules[modname][2]  # type: ignore[attr-defined]  # ty: ignore[unresolved-attribute]
                for fullname, targets in entry[2].items():
                    used.setdefault(fullname, set()).update(targets)


def _purge_modules(app: Sphinx, env: BuildEnvironment, docname: str) -> None:
    modules = getattr(env, '_viewcode_modules', {})

    for modname, entry in list(modules.items()):
        if entry is False:
            continue

        _code, _tags, used = entry
        for fullname, targets in list(used.items()):
            remaining = {target for target in targets if target[0] != docname}
            if remaining:
                used[fullname] = remaining
            else:
                del used[fullname]

        if len(used) == 0:
            modules.pop(modname)


class ViewcodeAnchorTransform(SphinxPostTransform):
    """Convert or remove viewcode_anchor nodes depends on builder."""

    default_priority = 100

    def run(self, **kwargs: Any) -> None:
        if is_supported_builder(
            self.env._builder_cls, self.config.viewcode_enable_epub
        ):
            self.convert_viewcode_anchors()
        else:
            self.remove_viewcode_anchors()

    def convert_viewcode_anchors(self) -> None:
        for node in self.document.findall(viewcode_anchor):
            anchor = nodes.inline('', _('[source]'), classes=['viewcode-link'])
            refnode = make_refnode(
                self.env._app.builder,
                node['refdoc'],
                node['reftarget'],
                quote(node['refid']),
                anchor,
            )
            node.replace_self(refnode)

    def remove_viewcode_anchors(self) -> None:
        for node in list(self.document.findall(viewcode_anchor)):
            node.parent.remove(node)
