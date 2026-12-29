"""Resolve Python objects and obtain source snapshots from providers or Python."""

from __future__ import annotations

import importlib
import inspect
import sys
import tokenize
import traceback
from collections.abc import Mapping
from functools import cached_property, partial
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, cast
from zipimport import zipimporter

from sphinx.errors import ExtensionError
from sphinx.ext.viewcode import SourceInfo, SourceLocation
from sphinx.ext.viewcode._shared import (
    _module_page,
    _plain_string,
    _Resolved,
    _run,
    _Snapshot,
    _source_error,
    _state,
)
from sphinx.locale import __
from sphinx.pycode import ModuleAnalyzer, _source_definitions
from sphinx.util import logging
from sphinx.util.inspect import safe_getattr

if TYPE_CHECKING:
    from typing import Any, Literal

    from sphinx.application import Sphinx
    from sphinx.ext.viewcode import SourceTag
    from sphinx.ext.viewcode._shared import (
        _Accessor,
        _Request,
    )
    from sphinx.pycode import _DefinitionIndex

logger = logging.getLogger(__name__)
_MISSING = object()


def _normalize(
    srcdir: Path,
    module: str,
    info: SourceInfo,
    *,
    definitions: _DefinitionIndex | None = None,
) -> _Snapshot:
    """Validate provider data and copy source tags into a pickleable snapshot."""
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
    """Look up a module once per reader, including unsuccessful lookups."""
    _run(app)
    state = _state(app.env)
    if module in state.fresh:
        return state.sources[module]

    info = app.events.emit_firstresult('viewcode-find-source-info', module)
    if info is None:
        legacy = app.events.emit_firstresult('viewcode-find-source', module)
        if legacy is not None:
            if not isinstance(legacy, tuple) or len(legacy) != 2:
                raise _source_error(
                    module, __('expected (code, tags) from viewcode-find-source')
                )
            info = SourceInfo(*legacy)
    elif not isinstance(info, SourceInfo):
        raise _source_error(
            module, __('expected SourceInfo from viewcode-find-source-info')
        )

    if info is None:
        snapshot = _analyze_module(app.srcdir, module, state.sources.get(module))
    else:
        snapshot = _normalize(app.srcdir, module, info)

    state.sources[module] = snapshot
    state.fresh.add(module)
    return snapshot


def _analyze_module(
    srcdir: Path, module: str, previous: _Snapshot | None
) -> _Snapshot | None:
    """Read Python source when no provider supplies a snapshot."""
    try:
        filename, code = ModuleAnalyzer.get_module_source(module)
        if code is None:
            if filename is None:
                return None
            with tokenize.open(filename) as stream:
                code = stream.read()

        index = None
        if previous is not None and previous.code == code:
            index = previous.definitions
        definitions = _source_definitions(module, code, filename, previous=index)
        tags = {
            name: occurrences[-1]
            for name, occurrences in definitions.occurrences.items()
        }
        loader = getattr(sys.modules.get(module), '__loader__', None)
        dependency = loader.archive if isinstance(loader, zipimporter) else filename
        info = SourceInfo(code, tags, dependency)
    except Exception:
        logger.debug(
            'viewcode could not analyze %s: %s', module, traceback.format_exc().rstrip()
        )
        return None

    return _normalize(srcdir, module, info, definitions=definitions)


def _unwrap(value: object, modname: str, attribute: str) -> object | None:
    """Follow explicit wrapper metadata, stopping at classes or cycles."""
    # Retain each object so a descriptor cannot recycle an earlier object's ID.
    seen: dict[int, object] = {}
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
    return value


def _runtime_location(
    modname: str, attribute: str, paths: dict[str, Path]
) -> _Resolved | None:
    """Locate a live Python implementation and record its import dependencies."""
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

        value = _unwrap(value, modname, attribute)
        if value is None:
            return None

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
            first_line=first_line,
            accessor=accessor,
            dependencies=tuple(sorted(dependencies)),
            kind=kind,
            provider_alias=attribute if attribute != fullname else None,
        )
    except AttributeError:
        logger.debug("Didn't find %s in %s", attribute, modname)
    except Exception as exc:
        logger.verbose(traceback.format_exc().rstrip())
        logger.verbose('viewcode cannot resolve %s.%s: %s', modname, attribute, exc)
    return None


def _resolve(app: Sphinx, request: _Request) -> _Resolved | None:
    """Reuse the reader binding for requests with the same source key."""
    key = request.source_key
    run = _run(app)
    state = _state(app.env)
    if key in state.fresh_bindings:
        return state.bindings[key]

    binding: _Resolved | None
    if request.explicit or not app.config.viewcode_follow_imported_members:
        binding = _Resolved(request.module, request.fullname)
    else:
        binding = _resolve_imported(app, request, run.paths)

    if binding is not None:
        _module_page(binding.module)
    state.bindings[key] = binding
    state.fresh_bindings.add(key)
    return binding


def _resolve_imported(
    app: Sphinx, request: _Request, paths: dict[str, Path]
) -> _Resolved | None:
    """Let providers identify the implementation before inspecting live objects."""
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
        return _Resolved(
            _plain_string(location.module), _plain_string(location.fullname)
        )

    module = app.events.emit_firstresult(
        'viewcode-follow-imported', request.module, request.fullname
    )
    if module is not None and not isinstance(module, str):
        raise ExtensionError(
            __('viewcode-follow-imported must return a module name or None')
        )
    if module:
        return _Resolved(_plain_string(module), request.fullname)

    return _runtime_location(request.module, request.fullname or '', paths)
