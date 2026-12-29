"""Resolve live Python objects without building a documentation project."""

from __future__ import annotations

import pickle
import sys
from functools import lru_cache, partial, wraps
from types import ModuleType, SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from sphinx.ext import viewcode

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def test_viewcode_fabricated_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    lookups: list[str] = []

    class Fabricated:
        def __init__(self, parent: object = None) -> None:
            self.parent = parent

        def __getattr__(self, name: str) -> object:
            if name != '__wrapped__':
                raise AttributeError(name)
            lookups.append(name)
            if len(lookups) > 8:
                pytest.fail('unbounded wrapper lookup')
            return Fabricated(self)

    module = ModuleType('fabricated_wrapper')
    module.__dict__['value'] = Fabricated()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    viewcode._runtime_location(module.__name__, 'value', {})
    assert lookups == []


def test_viewcode_wrapper_descriptor(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []

    def original() -> None:
        pass

    class Wrapper:
        def get_wrapped(self) -> Callable[[], None]:
            calls.append(self)
            return original

        __wrapped__ = property(get_wrapped)

    module = ModuleType('descriptor_wrapper')
    module.__dict__['value'] = Wrapper()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    result = viewcode._runtime_location(module.__name__, 'value', {})
    assert result is not None
    assert (result.module, result.fullname) == (
        original.__module__,
        original.__qualname__,
    )
    assert calls == [module.__dict__['value']]


def test_viewcode_fresh_wrapper_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(sys, 'getrecursionlimit', lambda: 8)

    class Wrapper:
        def __init__(self, parent: object = None) -> None:
            self.parent = parent

        def get_wrapped(self) -> Wrapper:
            calls.append(self)
            if len(calls) > 10:
                pytest.fail('unbounded wrapper chain')
            return Wrapper(self)

        __wrapped__ = property(get_wrapped)

    module = ModuleType('fresh_wrapper')
    module.__dict__['value'] = Wrapper()
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert viewcode._runtime_location(module.__name__, 'value', {}) is None
    assert len(calls) <= 8


@pytest.mark.parametrize('kind', ['mixed', 'cached', 'static', 'class', 'cycle'])
def test_viewcode_runtime_wrappers(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    def original(_cls: type[object] = object) -> None:
        pass

    @wraps(original)
    def wrapped() -> None:
        pass

    value: object
    if kind == 'mixed':
        wrapped.__dict__['__wrapped__'] = partial(original)
        value = partial(wrapped)
    elif kind == 'cached':
        value = lru_cache()(original)
    elif kind == 'static':
        value = staticmethod(original)
    elif kind == 'class':
        value = classmethod(original)
    else:
        wrapped.__dict__['__wrapped__'] = wrapped
        value = wrapped
    module = ModuleType('runtime_wrapper')
    module.__dict__['value'] = value
    monkeypatch.setitem(sys.modules, module.__name__, module)
    result = viewcode._runtime_location(module.__name__, 'value', {})
    if kind == 'cycle':
        assert result is None
    else:
        assert result is not None
        assert result.fullname == original.__qualname__


@pytest.mark.parametrize('base', [classmethod, staticmethod])
def test_viewcode_wrapper_classes(
    monkeypatch: pytest.MonkeyPatch, base: type[object]
) -> None:
    module = ModuleType('wrapper_class')
    module.__dict__['Wrapper'] = type(
        'Wrapper', (base,), {'__module__': module.__name__}
    )
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert viewcode._runtime_location(module.__name__, 'Wrapper', {}) == (
        viewcode._Resolved(module.__name__, 'Wrapper', kind='class')
    )


@pytest.mark.parametrize('fullname', [None, 'implemented'])
def test_viewcode_named_runtime_objects(
    monkeypatch: pytest.MonkeyPatch, fullname: str | None
) -> None:
    module = ModuleType('named_object')
    value = SimpleNamespace(__module__=module.__name__)
    if fullname is not None:
        value.__qualname__ = fullname
    module.__dict__['documented'] = value
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert viewcode._runtime_location(module.__name__, 'documented', {}) == (
        viewcode._Resolved(
            module.__name__,
            fullname or 'documented',
            provider_alias='documented' if fullname else None,
        )
    )


def test_viewcode_runtime_strings_are_pickleable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Label(str):  # ruff: ignore[subclass-builtin]
        __slots__ = ()

    def f() -> None:
        pass

    module = ModuleType('runtime_labels')
    module.__dict__['f'] = f
    f.__module__ = Label('runtime_labels')
    f.__qualname__ = Label('f')
    monkeypatch.setitem(sys.modules, module.__name__, module)
    binding = viewcode._runtime_location(module.__name__, 'f', {})
    assert binding is not None
    assert pickle.loads(pickle.dumps(binding)) == binding


def test_viewcode_static_descriptors(monkeypatch: pytest.MonkeyPatch) -> None:
    module = ModuleType('viewcode_descriptor_example')

    class Descriptor:
        def __get__(self, instance: object, owner: type[object]) -> object:
            pytest.fail('viewcode must not execute arbitrary class descriptors')

    class Example:
        value = Descriptor()

    module.__dict__['Example'] = Example
    monkeypatch.setitem(sys.modules, module.__name__, module)
    assert viewcode._runtime_location(module.__name__, 'Example.value', {}) is None


def test_viewcode_shares_resolved_module_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = ModuleType('viewcode_path_example')
    filename = tmp_path / 'example.py'
    module.__file__ = str(filename)

    def first() -> None:
        pass

    def second() -> None:
        pass

    module.__dict__.update(first=first, second=second)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    paths: dict[str, Path] = {}
    first_binding = viewcode._runtime_location(module.__name__, 'first', paths)
    second_binding = viewcode._runtime_location(module.__name__, 'second', paths)
    assert first_binding is not None
    assert second_binding is not None
    assert first_binding.dependencies == (filename,)
    assert first_binding.dependencies[0] is second_binding.dependencies[0]
