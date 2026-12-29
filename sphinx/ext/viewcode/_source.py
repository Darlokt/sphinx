"""Resolve the implementation of an imported Python object."""

from __future__ import annotations

import importlib
import inspect
import sys
import traceback
from functools import cached_property, partial
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, cast
from zipimport import zipimporter

from sphinx.ext.viewcode._shared import _Resolved
from sphinx.locale import __
from sphinx.util import logging
from sphinx.util.inspect import safe_getattr

if TYPE_CHECKING:
    from typing import Any, Literal

    from sphinx.ext.viewcode._shared import _Accessor


logger = logging.getLogger(__name__)
_MISSING = object()


def _plain_string(value: str) -> str:
    """Copy the underlying text without invoking an overridden __str__ method."""
    return str.__str__(value)  # ruff: ignore[unnecessary-dunder-call]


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
