"""Add links to highlighted source and back to Python object descriptions."""

from __future__ import annotations

import html
import importlib
import inspect
import json
import operator
import os
import sys
import tempfile
import tokenize
import traceback
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property, lru_cache, partial
from hashlib import sha256
from pathlib import Path, PurePosixPath
from types import ModuleType, NoneType
from typing import TYPE_CHECKING, Literal, NamedTuple, cast
from urllib.parse import quote
from zipimport import zipimporter

from docutils import nodes
from docutils.nodes import Element
from jinja2 import TemplateSyntaxError

import sphinx
from sphinx import addnodes
from sphinx.errors import ExtensionError
from sphinx.highlighting import _highlight_source as _highlight_html
from sphinx.locale import _, __
from sphinx.pycode import ModuleAnalyzer, _source_definitions
from sphinx.transforms import SphinxTransform
from sphinx.transforms.post_transforms import SphinxPostTransform
from sphinx.util import logging
from sphinx.util.display import status_iterator
from sphinx.util.inspect import safe_getattr
from sphinx.util.nodes import make_refnode, traverse_parent

if TYPE_CHECKING:
    from collections.abc import Iterator, Set
    from typing import Any

    from docutils.nodes import Node

    from sphinx.application import Sphinx
    from sphinx.builders import Builder
    from sphinx.builders.html import StandaloneHTMLBuilder
    from sphinx.environment import BuildEnvironment
    from sphinx.pycode import _DefinitionIndex
    from sphinx.util.tags import Tags
    from sphinx.util.typing import ExtensionMetadata

logger = logging.getLogger(__name__)
OUTPUT_DIRNAME = '_modules'
_OVERVIEW_PAGE = (PurePosixPath(OUTPUT_DIRNAME) / 'index').as_posix()
_MISSING = object()
type SourceTag = tuple[Literal['class', 'def', 'other'], int, int]
type _Accessor = Literal['getter', 'setter', 'deleter']
type _SourceKey = tuple[str, str | None, bool]


@dataclass(frozen=True, slots=True)
class SourceInfo:
    """A complete module source snapshot supplied by an extension.

    ``tags`` maps source names to ``(kind, first_line, last_line)`` tuples.
    Published ranges use one-based, inclusive lines. ``filename`` is a dependency,
    absolute or relative to the source directory. ``lexer`` overrides the source
    lexer.
    Viewcode copies the mapping when accepting the snapshot.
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


class _Resolved(NamedTuple):
    module: str
    fullname: str | None
    first_line: int | None = None
    accessor: _Accessor | None = None
    dependencies: tuple[Path, ...] = ()
    kind: Literal['class', 'def'] | None = None
    provider_alias: str | None = None


class _Request(NamedTuple):
    module: str
    fullname: str | None
    target_id: str | None
    explicit: bool = False
    conditions: tuple[str, ...] = ()
    target_conditions: tuple[str, ...] = ()

    @property
    def source_key(self) -> _SourceKey:
        return self.module, self.fullname, self.explicit


@dataclass(frozen=True, slots=True)
class _Snapshot:
    code: str
    tags: dict[str, SourceTag]
    filename: Path | None
    lexer: str | None
    definitions: _DefinitionIndex | None = None


@dataclass
class _State:
    requests: dict[str, set[_Request]] = field(default_factory=dict)
    bindings: dict[_SourceKey, _Resolved | None] = field(default_factory=dict)
    sources: dict[str, _Snapshot | None] = field(default_factory=dict)
    # Serialized for worker merging, but reset at the beginning of every build.
    fresh_bindings: set[_SourceKey] = field(default_factory=set)
    fresh: set[str] = field(default_factory=set)


@dataclass
class _Page:
    snapshot: _Snapshot
    tags: dict[str, SourceTag] = field(default_factory=dict)
    backlinks: dict[str, tuple[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class _PublicationPlan:
    pages: dict[str, _Page]
    links: dict[tuple[str, _Request], tuple[str, str]]


@dataclass
class _Run:
    process_id: int = field(default_factory=os.getpid)
    pending_rereads: set[str] = field(default_factory=set)
    paths: dict[str, Path] = field(default_factory=dict)
    conflicts: set[str] = field(default_factory=set)
    binding_conflicts: set[_SourceKey] = field(default_factory=set)
    plan: _PublicationPlan | None = None
    previous_owners: set[str] = field(default_factory=set)
    link_signatures: dict[str, str] | None = None
    highlight_keys: set[str] = field(default_factory=set)
    collected: bool = False


def _state(env: BuildEnvironment) -> _State:
    state = getattr(env, '_viewcode_state', None)
    if state is None:
        state = _State()
        env.__dict__['_viewcode_state'] = state
    return cast('_State', state)


def _run(app: Sphinx) -> _Run:
    run = getattr(app, '_viewcode_run', None)
    if run is not None and run.process_id != os.getpid() and run.plan is not None:
        # Writing workers consume the same immutable publication plan.
        run.process_id = os.getpid()
    if run is None or run.process_id != os.getpid():
        if run is not None:
            # Forked readers acquire their own module snapshots. A later worker
            # may inherit a snapshot merged from an earlier worker.
            _state(app.env).fresh.clear()
            _state(app.env).fresh_bindings.clear()
        run = _Run()
        app.__dict__['_viewcode_run'] = run
    return cast('_Run', run)


@lru_cache(maxsize=512)
def _module_page(module: str) -> str:
    if (
        not module
        or any(part in {'', '.', '..'} for part in module.split('.'))
        or any(c in module for c in '/\\\x00')
    ):
        raise ExtensionError(__('Invalid viewcode module name: %r') % module)
    return PurePosixPath(OUTPUT_DIRNAME, *module.split('.')).as_posix()


def _source_error(module: str, detail: str) -> ExtensionError:
    return ExtensionError(__('Invalid viewcode source for %r: %s') % (module, detail))


def _plain_string(value: str) -> str:
    # Preserve the underlying text even if a subclass customizes str().
    return str.__str__(value)  # ruff: ignore[unnecessary-dunder-call]


def _normalize(
    srcdir: Path,
    module: str,
    info: SourceInfo,
    *,
    definitions: _DefinitionIndex | None = None,
) -> _Snapshot:
    _module_page(module)
    if not isinstance(info.code, str) or not isinstance(info.tags, Mapping):
        raise _source_error(module, __('expected source text and a tag mapping'))
    tags: dict[str, SourceTag] = {}
    for name, tag in info.tags.items():
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(tag, tuple)
            or len(tag) != 3
        ):
            raise _source_error(module, __('invalid source tag %r') % (name,))
        kind, start, end = tag
        if (
            not isinstance(kind, str)
            or kind not in {'class', 'def', 'other'}
            or type(start) is not int
            or type(end) is not int
        ):
            raise _source_error(
                module, __('invalid source range for %r: %r') % (name, tag)
            )
        # A provider's tuple and string subclasses can carry unpickleable
        # state. Keep plain, immutable tags shared with the definition index.
        if type(tag) is not tuple or type(kind) is not str:
            tag = cast('SourceTag', (_plain_string(kind), start, end))
        tags[_plain_string(name)] = tag
    if info.lexer is not None and (not isinstance(info.lexer, str) or not info.lexer):
        raise _source_error(module, __('expected a nonempty lexer name'))
    filename = None if info.filename is None else (srcdir / info.filename).resolve()
    lexer = _plain_string(info.lexer) if info.lexer is not None else None
    return _Snapshot(_plain_string(info.code), tags, filename, lexer, definitions)


def _acquire(app: Sphinx, module: str) -> _Snapshot | None:
    _run(app)
    state = _state(app.env)
    if module in state.fresh:
        return state.sources[module]
    info = app.events.emit_firstresult('viewcode-find-source-info', module)
    definitions = None
    if info is not None:
        if not isinstance(info, SourceInfo):
            raise _source_error(
                module, __('expected SourceInfo from viewcode-find-source-info')
            )
    else:
        legacy = app.events.emit_firstresult('viewcode-find-source', module)
        if legacy is not None:
            if not isinstance(legacy, tuple) or len(legacy) != 2:
                raise _source_error(
                    module, __('expected (code, tags) from viewcode-find-source')
                )
            info = SourceInfo(*legacy)
        else:
            try:
                filename, code = ModuleAnalyzer.get_module_source(module)
                if code is None:
                    if filename is None:
                        state.sources[module] = None
                        state.fresh.add(module)
                        return None
                    with tokenize.open(filename) as stream:
                        code = stream.read()
                previous = state.sources.get(module)
                definitions = _source_definitions(
                    module,
                    code,
                    filename,
                    previous=previous.definitions
                    if previous is not None and previous.code == code
                    else None,
                )
                tags = {
                    name: occurrences[-1]
                    for name, occurrences in definitions.occurrences.items()
                }
                loader = getattr(sys.modules.get(module), '__loader__', None)
                dependency = (
                    loader.archive if isinstance(loader, zipimporter) else filename
                )
                info = SourceInfo(code, tags, dependency)
            except Exception:
                logger.debug(
                    'viewcode could not analyze %s: %s',
                    module,
                    traceback.format_exc().rstrip(),
                )
                state.fresh.add(module)
                state.sources[module] = None
                return None
    snapshot = _normalize(app.srcdir, module, info, definitions=definitions)
    state.sources[module] = snapshot
    state.fresh.add(module)
    return snapshot


def _runtime_location(
    modname: str, attribute: str, paths: dict[str, Path]
) -> _Resolved | None:
    dependencies: set[Path] = set()
    value: Any
    try:
        parts = modname.split('.')
        for i in range(len(parts), 0, -1):
            try:
                value = importlib.import_module('.'.join(parts[:i]))
                break
            except ModuleNotFoundError:
                continue
            except BaseException as exc:
                # User imports can raise SystemExit as well as ordinary errors.
                raise ImportError(__('viewcode failed to import %r') % modname) from exc
        else:
            return None
        for attr in [*parts[i:], *attribute.split('.')]:
            if isinstance(value, ModuleType):
                filename = getattr(value, '__file__', None)
                loader = getattr(value, '__loader__', None)
                if isinstance(loader, zipimporter):
                    filename = loader.archive
                if filename:
                    if filename not in paths:
                        paths[filename] = Path(filename).resolve()
                    dependencies.add(paths[filename])
                value = getattr(value, attr)  # Preserve lazy module exports.
            else:
                value = inspect.getattr_static(value, attr)
        accessor: _Accessor | None = None
        if isinstance(value, property):
            for role, function in [
                ('getter', value.fget),
                ('setter', value.fset),
                ('deleter', value.fdel),
            ]:
                if function is not None:
                    accessor = cast('_Accessor', role)
                    value = function
                    break
            else:
                return None
        elif isinstance(value, cached_property):
            value = value.func
            accessor = 'getter'
        if isinstance(value, (staticmethod, classmethod)):
            value = value.__func__
        if inspect.ismethod(value):
            value = value.__func__
        seen: dict[int, Any] = {}
        limit = sys.getrecursionlimit()
        while not inspect.isclass(value):
            if id(value) in seen or len(seen) >= limit:
                logger.verbose(
                    'viewcode found a wrapper cycle or exceeded its limit in %s.%s',
                    modname,
                    attribute,
                )
                return None
            if isinstance(value, partial):
                wrapped = value.func
            elif inspect.getattr_static(value, '__wrapped__', _MISSING) is not _MISSING:
                # Read real wrapper descriptors once, without fabricating attributes.
                wrapped = safe_getattr(value, '__wrapped__')
            else:
                break
            seen[id(value)] = value
            value = wrapped
        module = getattr(value, '__module__', None)
        if not isinstance(module, str) or not module:
            return None
        # Named exports such as special forms and sentinels retain source tags.
        fullname = getattr(value, '__qualname__', None)
        if (
            fullname is None
            and inspect.getattr_static(value, '__get__', _MISSING) is _MISSING
        ):
            fullname = attribute
        if not isinstance(fullname, str) or not fullname:
            return None
        kind: Literal['class', 'def'] | None = None
        first_line = None
        if inspect.isclass(value):
            kind = 'class'
            # Never inherit a base class's source line.
            line = vars(value).get('__firstlineno__')
            if type(line) is int:
                first_line = line
        elif inspect.isroutine(value):
            kind = 'def'
            if (code := getattr(value, '__code__', None)) is not None:
                first_line = code.co_firstlineno
        return _Resolved(
            _plain_string(module),
            _plain_string(fullname),
            first_line,
            accessor,
            tuple(sorted(dependencies)),
            kind,
            provider_alias=attribute if attribute != fullname else None,
        )
    except AttributeError:
        logger.debug("Didn't find %s in %s", attribute, modname)
    except Exception as exc:
        logger.verbose(traceback.format_exc().rstrip())
        logger.verbose('viewcode cannot resolve %s.%s: %s', modname, attribute, exc)
    return None


def _resolve(app: Sphinx, request: _Request) -> _Resolved | None:
    key = request.source_key
    run = _run(app)
    state = _state(app.env)
    if key in state.fresh_bindings:
        return state.bindings[key]
    result: _Resolved | None
    if request.explicit or not app.config.viewcode_follow_imported_members:
        result = _Resolved(request.module, request.fullname)
    else:
        location = app.events.emit_firstresult(
            'viewcode-resolve-source', request.module, request.fullname
        )
        if location is not None:
            if (
                not isinstance(location, SourceLocation)
                or not isinstance(location.module, str)
                or not isinstance(location.fullname, str)
                or not location.fullname
            ):
                raise ExtensionError(
                    __('viewcode-resolve-source must return SourceLocation or None')
                )
            result = _Resolved(
                _plain_string(location.module), _plain_string(location.fullname)
            )
        else:
            module = app.events.emit_firstresult(
                'viewcode-follow-imported', request.module, request.fullname
            )
            if module is not None and not isinstance(module, str):
                raise ExtensionError(
                    __('viewcode-follow-imported must return a module name or None')
                )
            result = (
                _Resolved(_plain_string(module), request.fullname)
                if module
                else _runtime_location(
                    request.module, request.fullname or '', run.paths
                )
            )
    if result is not None:
        _module_page(result.module)
    state.bindings[key] = result
    state.fresh_bindings.add(key)
    return result


class viewcode_anchor(Element):
    """A pending source link, converted or removed during post-transforms."""


def make_source_link(
    app: Sphinx,
    modname: str,
    fullname: str | None = None,
    *,
    target_id: str | None = None,
) -> Element:
    """Request source output and return a node for the current document.

    Call while reading that document. ``fullname=None`` requests an entire
    module. ``target_id`` is an existing documentation ID, not a Python name.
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


def _conditions(node: Element) -> tuple[str, ...]:
    return tuple(parent['expr'] for parent in traverse_parent(node, addnodes.only))


def _visible(tags: Tags, conditions: tuple[str, ...]) -> bool:
    for expr in conditions:
        try:
            if not tags.eval_condition(expr):
                return False
        except (TemplateSyntaxError, TypeError, ValueError):
            # OnlyNodeTransform keeps malformed conditions and reports them
            # with their original source location when resolving the doctree.
            continue
    return True


class _CollectSourceLinks(SphinxTransform):
    """Collect attached links after all doctree-read handlers have run."""

    default_priority = 881

    def apply(self, **kwargs: Any) -> None:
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
            source = _resolve(env._app, request)
            if source is not None:
                snapshot = _acquire(env._app, source.module)
                _dependencies(env._app, docname, source, snapshot)


def _dependencies(
    app: Sphinx, docname: str, source: _Resolved, snapshot: _Snapshot | None
) -> None:
    dependencies = app.env.dependencies.setdefault(docname, set())
    for filename in source.dependencies:
        if filename not in dependencies:
            app.env.note_dependency(filename, docname=docname)
    if (
        snapshot is not None
        and snapshot.filename is not None
        and snapshot.filename not in dependencies
    ):
        app.env.note_dependency(snapshot.filename, docname=docname)


def doctree_read(app: Sphinx, doctree: Node) -> None:
    for objnode in doctree.findall(addnodes.desc):
        if objnode.get('domain') != 'py':
            continue
        signatures = [
            node for node in objnode if isinstance(node, addnodes.desc_signature)
        ]
        target = next((node['ids'][0] for node in signatures if node.get('ids')), None)
        names: set[tuple[str, str]] = set()
        for node in signatures:
            module, name = node.get('module'), node.get('fullname')
            if not module or not name or (module, name) in names:
                continue
            names.add((module, name))
            target_id = node['ids'][0] if node.get('ids') else target
            node += _pending_link(app, _Request(module, name, target_id))


def env_get_outdated(
    app: Sphinx,
    env: BuildEnvironment,
    added: Set[str],
    changed: Set[str],
    removed: Set[str],
) -> list[str]:
    state = _state(env)
    state.fresh.clear()
    state.fresh_bindings.clear()
    app.__dict__['_viewcode_run'] = _Run()
    return []


def env_before_read_docs(
    app: Sphinx, env: BuildEnvironment, docnames: list[str]
) -> None:
    # Only now has the builder combined all env-get-outdated results. A new
    # read can retire a request whose input no longer exists.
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
            source = _resolve(app, request)
            if source != previous_bindings.get(request.source_key):
                outdated.add(docname)
            if source is not None:
                if source.module not in changed_sources:
                    snapshot = _acquire(app, source.module)
                    changed_sources[source.module] = snapshot != previous.get(
                        source.module
                    )
                snapshot = state.sources[source.module]
                _dependencies(app, docname, source, snapshot)
                if changed_sources[source.module]:
                    outdated.add(docname)
    run.pending_rereads.update(outdated)
    docnames.extend(sorted(outdated))


def env_purge_doc(app: Sphinx, env: BuildEnvironment, docname: str) -> None:
    _run(app).pending_rereads.discard(docname)
    _state(env).requests.pop(docname, None)


def env_merge_info(
    app: Sphinx, env: BuildEnvironment, docnames: Set[str], other: BuildEnvironment
) -> None:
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
        # Only requests read by this batch may contribute current bindings;
        # the worker can also contain inherited results from earlier batches.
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
        source = incoming.sources[module]
        if module not in state.fresh or state.sources[module] is None:
            state.sources[module] = source
        elif source is not None and source != state.sources[module]:
            # Report after all workers have joined, rather than raising from
            # a parallel task's result callback during process cleanup.
            run.conflicts.add(module)
        state.fresh.add(module)


def _select_definition(
    source: _Resolved, snapshot: _Snapshot
) -> tuple[str, SourceTag] | None:
    name = source.fullname
    if name is None:
        return None
    tag: SourceTag | None
    if snapshot.definitions is not None:
        tag = snapshot.definitions.find(
            name,
            first_line=source.first_line,
            accessor=source.accessor,
            kind=source.kind,
        )
    else:
        # Providers can key a definition by its documented alias even when
        # Python identifies the implementation under a different name.
        if source.provider_alias is not None and source.provider_alias in snapshot.tags:
            name = source.provider_alias
        tag = snapshot.tags.get(name)
    return (name, tag) if tag is not None else None


def _source_line_count(code: str) -> int:
    # Pygments normalizes CRLF and CR. Other separators, such as a form
    # feed in a comment, are part of the line and must survive decoration.
    code = code.replace('\r\n', '\n').replace('\r', '\n')
    return code.removesuffix('\n').count('\n') + 1


def _validated_ranges(
    module: str, code: str, tags: Mapping[str, SourceTag]
) -> dict[str, SourceTag]:
    """Accept selected render intervals in source order without changing metadata."""
    line_count = _source_line_count(code)
    ranges: dict[str, SourceTag] = {}
    stack: list[int] = []
    for name, tag in sorted(
        tags.items(),
        key=lambda item: (item[1][1], -min(item[1][2], line_count), item[0]),
    ):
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


def _check_conflicts(run: _Run) -> None:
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
    # A later env-before-read-docs listener can cancel a scheduled reread.
    # Its saved doctree still owns the original requests.
    for docname in sorted(run.pending_rereads):
        for request in state.requests.get(docname, ()):
            source = _resolve(app, request)
            if source is not None:
                _dependencies(app, docname, source, _acquire(app, source.module))


def _prune_state(state: _State) -> None:
    # Hidden requests can become visible in another build using this environment.
    keys = {
        request.source_key
        for requests in state.requests.values()
        for request in requests
    }
    assert keys <= state.fresh_bindings
    state.bindings = {key: state.bindings[key] for key in keys}
    state.fresh_bindings = keys
    modules = {
        source.module for source in state.bindings.values() if source is not None
    }
    assert modules <= state.fresh
    state.sources = {module: state.sources[module] for module in modules}
    state.fresh = modules


def _build_publication_plan(state: _State, tags: Tags) -> _PublicationPlan:
    """Select visible definitions, their fragments and one backlink per occurrence."""
    pages: dict[str, _Page] = {}
    links: dict[tuple[str, _Request], tuple[str, str]] = {}
    occurrences: dict[str, dict[tuple[str, SourceTag], list[tuple[str, _Request]]]] = {}
    for docname, requests in state.requests.items():
        for request in requests:
            source = state.bindings[request.source_key]
            if source is None or not _visible(tags, request.conditions):
                continue
            snapshot = state.sources[source.module]
            if snapshot is None:
                continue
            if source.fullname is None:
                pages.setdefault(source.module, _Page(snapshot))
                links[docname, request] = _module_page(source.module), ''
            elif (definition := _select_definition(source, snapshot)) is not None:
                occurrences.setdefault(source.module, {}).setdefault(
                    definition, []
                ).append((docname, request))

    for module, definitions in sorted(occurrences.items()):
        snapshot = state.sources[module]
        assert snapshot is not None
        page = pages.setdefault(module, _Page(snapshot))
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


def env_updated(app: Sphinx, env: BuildEnvironment) -> list[str]:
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
    if isinstance(app.builder, StandaloneHTMLBuilder) and is_supported_builder(
        env._builder_cls, True
    ):
        if plan.pages:
            planned = {_module_page(name) for name in plan.pages}
            _check_output_paths(app.builder, planned | {_OVERVIEW_PAGE})
        # Disabling viewcode in EPUB still needs to remove previously written links.
        writes.update(_changed_links(app, app.builder, run, plan))
    return sorted(writes)


def _check_output_paths(builder: StandaloneHTMLBuilder, planned: set[str]) -> None:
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


def _link_signatures(
    builder: StandaloneHTMLBuilder, plan: _PublicationPlan
) -> dict[str, str]:
    """Describe both the source links and the IDs required in each document."""
    owners: dict[str, list[str]] = {}
    for (docname, request), (page, anchor) in plan.links.items():
        uri = builder.get_relative_uri(docname, page)
        owners.setdefault(docname, []).append(json.dumps((request, uri, anchor)))
    # An only condition can hide a target independently of its source link.
    for source_page in plan.pages.values():
        for docname, target in source_page.backlinks.values():
            owners[docname].append(json.dumps(target))
    return {
        docname: sha256('\n'.join(sorted(entries)).encode()).hexdigest()
        for docname, entries in owners.items()
    }


def _changed_links(
    app: Sphinx,
    builder: StandaloneHTMLBuilder,
    run: _Run,
    plan: _PublicationPlan,
) -> set[str]:
    # The environment is shared across outputs and saved before writing. Its
    # current requests cannot tell us which links each output still contains.
    current = _link_signatures(builder, plan)
    path = _links_path(app)
    previous = _read_links(path)
    if previous is None:
        # Keep owners from before purge, including a removed last directive.
        previous = dict.fromkeys(run.previous_owners, '')
    changed = {
        docname
        for docname in previous.keys() | current.keys()
        if docname in app.env.found_docs
        and (
            previous.get(docname) != current.get(docname)
            or not builder.get_output_path(docname).is_file()
        )
    }
    if changed or previous != current:
        # A partial write can leave either version on disk. Keep these owners
        # dirty until collection and the entire build succeed.
        try:
            _write_json(path, current | dict.fromkeys(changed, ''))
        except OSError as exc:
            msg = __('Cannot update viewcode link record %s before writing output: %s')
            raise ExtensionError(msg % (path, exc)) from exc
        run.link_signatures = current
    return changed


def _links_path(app: Sphinx) -> Path:
    # Different file suffixes can leave independent sets of documents on disk.
    builder = cast('StandaloneHTMLBuilder', app.builder)
    key = sha256(
        b'\0'.join((
            os.fsencode(app.outdir.resolve()),
            builder.name.encode(),
            os.fsencode(builder.out_suffix),
        ))
    ).hexdigest()
    return app.doctreedir / f'viewcode-links-{key}.json'


def _read_links(path: Path) -> dict[str, str] | None:
    try:
        data = json.loads(path.read_text(encoding='utf8'))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        # The environment may have lost owners since this output was written.
        msg = __('Cannot read viewcode link record %s: %s')
        raise ExtensionError(msg % (path, exc)) from exc
    if not isinstance(data, dict) or not all(
        isinstance(value, str) for value in data.values()
    ):
        raise ExtensionError(__('Invalid viewcode link record: %s') % path)
    return data


def get_source_pages(app: Sphinx) -> dict[str, str]:
    """Return published modules and logical page names after finalization.

    Call from ``write-started`` or a later event. The returned dictionary is
    independent of viewcode's state and is ordered by module name.
    """
    run = _run(app)
    if run.plan is None:
        raise ExtensionError(__('Viewcode source pages have not been finalized'))
    return {name: _module_page(name) for name in sorted(run.plan.pages)}


def is_supported_builder(builder: type[Builder], viewcode_enable_epub: bool) -> bool:
    return (
        builder.format == 'html'
        and builder.name != 'singlehtml'
        and (not builder.name.startswith('epub') or viewcode_enable_epub)
    )


class ViewcodeAnchorTransform(SphinxPostTransform):
    """Resolve pending requests against the finalized publication plan."""

    default_priority = 100

    def run(self, **kwargs: Any) -> None:
        plan = _run(self.env._app).plan
        links = plan.links if plan is not None else {}
        for node in list(self.document.findall(viewcode_anchor)):
            request = node.get('request')
            link = links.get((node['refdoc'], request)) if request is not None else None
            if link is not None:
                page, fragment = link
                inline = nodes.inline('', _('[source]'), classes=['viewcode-link'])
                node.replace_self(
                    make_refnode(
                        self.env._app.builder,
                        node['refdoc'],
                        page,
                        quote(fragment),
                        inline,
                    )
                )
            else:
                node.parent.remove(node)


def _highlight_cache_dir(app: Sphinx) -> Path | None:
    directory = app.doctreedir / 'viewcode' / 'highlight-v1'
    try:
        if directory.resolve().is_relative_to(app.doctreedir.resolve()):
            return directory
    except OSError:
        logger.debug('viewcode highlighting cache is inaccessible', exc_info=True)
    return None


def _read_highlight(path: Path, identity: str) -> str | None:
    try:
        if path.is_symlink():
            return None
        data = json.loads(path.read_text(encoding='utf8'))
        if (
            isinstance(data, dict)
            and data.get('identity') == identity
            and isinstance(body := data.get('body'), str)
            and data.get('sha256')
            == sha256(body.encode(errors='surrogatepass')).hexdigest()
        ):
            return body
    except (OSError, ValueError):
        logger.debug('viewcode highlighting cache miss: %s', path, exc_info=True)
    return None


def _write_highlight(path: Path, identity: str, body: str) -> None:
    try:
        _write_json(
            path,
            {
                'identity': identity,
                'body': body,
                'sha256': sha256(body.encode(errors='surrogatepass')).hexdigest(),
            },
        )
    except OSError:
        logger.debug('viewcode could not cache highlighting: %s', path, exc_info=True)


def _write_json(path: Path, data: Mapping[str, str]) -> None:
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf8',
            dir=path.parent,
            prefix='.viewcode-',
            delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream)
        temporary.replace(path)
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.debug('viewcode could not remove cache temporary: %s', temporary)


def _highlight_source(app: Sphinx, snapshot: _Snapshot) -> str:
    language = snapshot.lexer or (
        app.config.highlight_language
        if app.config.highlight_language in {'default', 'none'}
        else 'python'
    )
    builder = cast('StandaloneHTMLBuilder', app.builder)
    path: Path | None = None

    def read(identity: str) -> str | None:
        nonlocal path
        directory = _highlight_cache_dir(app)
        if directory is None:
            return None
        key = sha256(identity.encode()).hexdigest()
        _run(app).highlight_keys.add(key)
        path = directory / f'{key}.json'
        return _read_highlight(path, identity)

    def write(identity: str, body: str) -> None:
        if path is not None:
            _write_highlight(path, identity, body)

    return _highlight_html(
        builder.highlighter,
        snapshot.code,
        language,
        opts=app.config.highlight_options.get(language, {}),
        linenos=app.config.viewcode_line_numbers,
        read=read,
        write=write,
    )


def _decorate_source(app: Sphinx, module: str, page: _Page, highlighted: str) -> str:
    from sphinx.builders._epub_base import EpubBuilder

    before, opening, rest = highlighted.partition('<pre>')
    body, closing, after = rest.rpartition('</pre>')
    lines = body.removesuffix('\n').split('\n')
    if (
        not opening
        or not closing
        or len(lines) != _source_line_count(page.snapshot.code)
    ):
        builder = cast('StandaloneHTMLBuilder', app.builder)
        raise ExtensionError(
            __(
                'Viewcode highlighter %s for %r did not preserve source lines '
                'in a preformatted block'
            )
            % (type(builder.highlighter).__qualname__, module)
        )
    openings: dict[int, list[str]] = {}
    closings: dict[int, int] = {}
    for name, (_kind, start, end) in page.tags.items():
        openings.setdefault(start, []).append(name)
        closings[end] = closings.get(end, 0) + 1
    pagename = _module_page(module)
    uris: dict[str, str] = {}
    for line in range(1, len(lines) + 1):
        prefix = ''
        for name in openings.get(line, ()):
            prefix += (
                f'<div class="viewcode-block" id="{html.escape(name, quote=True)}">\n'
            )
            if name in page.backlinks:
                docname, target = page.backlinks[name]
                if docname not in uris:
                    uris[docname] = app.builder.get_relative_uri(pagename, docname)
                if isinstance(app.builder, EpubBuilder):
                    target = app.builder._document_fragment(docname, target)
                uri = uris[docname] + '#' + quote(target)
                prefix += (
                    f'<a class="viewcode-back" href="{html.escape(uri, quote=True)}">'
                    f'{_("[docs]")}</a>\n'
                )
        lines[line - 1] = prefix + lines[line - 1] + '</div>\n' * closings.get(line, 0)
    return '\n'.join([before + opening, *lines, closing + after.rstrip('\n')])


def _module_index(app: Sphinx, modules: Set[str]) -> str:
    children: dict[str, list[str]] = {'': []}
    for name in sorted(modules):
        parent = name.rpartition('.')[0]
        while parent and parent not in modules:
            parent = parent.rpartition('.')[0]
        children.setdefault(parent, []).append(name)

    def render(parent: str) -> str:
        result = ['<ul>']
        for name in children.get(parent, []):
            uri = app.builder.get_relative_uri(_OVERVIEW_PAGE, _module_page(name))
            result.append(
                f'<li><a href="{html.escape(uri, quote=True)}">{html.escape(name)}</a>'
            )
            if name in children:
                result.append(render(name))
            result.append('</li>')
        result.append('</ul>')
        return ''.join(result)

    return render('')


def collect_pages(app: Sphinx) -> Iterator[tuple[str, dict[str, Any], str]]:
    modules = get_source_pages(app)
    run = _run(app)
    plan = run.plan
    assert plan is not None
    for module, pagename in status_iterator(
        modules.items(),
        __('highlighting module code... '),
        'blue',
        len(modules),
        app.config.verbosity,
        operator.itemgetter(0),
    ):
        parents = []
        parent = module.rpartition('.')[0]
        while parent:
            if parent in modules:
                parents.append({
                    'link': app.builder.get_relative_uri(pagename, modules[parent]),
                    'title': html.escape(parent),
                })
            parent = parent.rpartition('.')[0]
        parents.append({
            'link': app.builder.get_relative_uri(pagename, _OVERVIEW_PAGE),
            'title': _('Module code'),
        })
        parents.reverse()
        yield (
            pagename,
            {
                'parents': parents,
                'html_exclusive_page': True,
                'epub_current_build_only': True,
                'title': html.escape(module),
                'body': _('<h1>Source code for %s</h1>') % html.escape(module)
                + _decorate_source(
                    app,
                    module,
                    plan.pages[module],
                    _highlight_source(app, plan.pages[module].snapshot),
                ),
            },
            'page.html',
        )
    if modules:
        yield (
            _OVERVIEW_PAGE,
            {
                'title': _('Overview: module code'),
                'html_exclusive_page': True,
                'epub_current_build_only': True,
                'body': _('<h1>All modules for which code is available</h1>')
                + _module_index(app, set(modules)),
            },
            'page.html',
        )

    run.collected = True


def build_finished(app: Sphinx, exception: Exception | None) -> None:
    run = _run(app)
    if exception is not None or app.statuscode or not run.collected:
        return
    if app.builder._write_failed:
        return
    if app._warncount:
        from sphinx.builders.dirhtml import DirectoryHTMLBuilder
        from sphinx.builders.epub3 import Epub3Builder
        from sphinx.builders.html import StandaloneHTMLBuilder

        # Other writers may report a failed write only through a warning.
        # Sphinx sets the exit status for -W after build-finished.
        if app._fail_on_warnings or type(app.builder) not in {
            StandaloneHTMLBuilder,
            DirectoryHTMLBuilder,
            Epub3Builder,
        }:
            return
    elif is_supported_builder(app.env._builder_cls, app.config.viewcode_enable_epub):
        _prune_highlights(app)
    if run.link_signatures is not None:
        try:
            _write_json(_links_path(app), run.link_signatures)
        except OSError:
            # The dirty record remains in place and forces a retry next build.
            logger.debug('viewcode could not confirm delivered links', exc_info=True)


def _prune_highlights(app: Sphinx) -> None:
    directory = _highlight_cache_dir(app)
    if directory is None:
        return
    try:
        for path in directory.glob('*.json'):
            if (
                len(path.stem) == 64
                and all(c in '0123456789abcdef' for c in path.stem)
                and path.stem not in _run(app).highlight_keys
            ):
                path.unlink(missing_ok=True)
    except OSError:
        logger.debug('viewcode could not prune highlighting cache', exc_info=True)


def setup(app: Sphinx) -> ExtensionMetadata:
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
