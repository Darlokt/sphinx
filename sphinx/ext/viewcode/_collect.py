"""Collect document requests, merge reader results and finalize source links."""

from __future__ import annotations

import posixpath
from typing import TYPE_CHECKING
from urllib.parse import quote

from docutils import nodes
from docutils.nodes import Element

from sphinx import addnodes
from sphinx.ext.viewcode._shared import (
    OUTPUT_DIRNAME,
    is_supported_builder,
)
from sphinx.ext.viewcode._source import SourceInfo, _normalize, _runtime_location
from sphinx.locale import _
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


def env_merge_info(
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


def env_purge_doc(app: Sphinx, env: BuildEnvironment, docname: str) -> None:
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
