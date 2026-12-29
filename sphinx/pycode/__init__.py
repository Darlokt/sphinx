"""Utilities parsing and analyzing Python code."""

from __future__ import annotations

import sys
import tokenize
from dataclasses import dataclass, replace
from importlib import import_module
from typing import TYPE_CHECKING

from sphinx.errors import PycodeError
from sphinx.pycode.parser import Parser
from sphinx.util._pathlib import _StrPath

if TYPE_CHECKING:
    import os
    from inspect import Signature
    from pathlib import Path
    from typing import Any, Literal

    from sphinx.pycode.parser import _DefinitionTag

_DEFINITION_INDEX_VERSION = (4, sys.implementation.name, sys.version_info[:2])


@dataclass(frozen=True, slots=True)
class _DefinitionIndex:
    """Owned, complete source ranges; no parser or live Python objects."""

    occurrences: dict[str, tuple[_DefinitionTag, ...]]
    accessors: dict[_DefinitionTag, frozenset[str]]
    version: tuple[int, str, tuple[int, int]]

    @classmethod
    def from_parser(cls, parser: Parser) -> _DefinitionIndex:
        """Match accessor roles from the AST to the token-based source ranges."""
        occurrences = {
            name: tuple(tags) for name, tags in parser.definition_occurrences.items()
        }
        accessors = {}
        for name, decorators in parser.accessors.items():
            for tag in occurrences.get(name, ()):
                _, start, end = tag
                roles = frozenset(
                    role for line, role in decorators if start <= line <= end
                )
                if roles:
                    accessors[tag] = roles
        return cls(occurrences, accessors, _DEFINITION_INDEX_VERSION)

    def copy(self) -> _DefinitionIndex:
        return replace(
            self, occurrences=self.occurrences.copy(), accessors=self.accessors.copy()
        )

    def find(
        self,
        name: str,
        *,
        first_line: int | None = None,
        accessor: str | None = None,
        kind: Literal['class', 'def'] | None = None,
    ) -> _DefinitionTag | None:
        occurrences = self.occurrences.get(name, ())
        if not occurrences:
            return None
        if first_line is None and accessor is None and kind is None:
            return occurrences[-1]

        candidates = []
        for tag in occurrences:
            tag_kind, start, end = tag
            if kind is not None and tag_kind != kind:
                continue
            matches_line = first_line is not None and start <= first_line <= end
            if accessor is not None:
                roles = self.accessors.get(tag)
                # property(func) can point at an undecorated function, but
                # a stale line must never select a different accessor.
                if roles is None:
                    if tag_kind != 'def' or not matches_line:
                        continue
                elif accessor not in roles:
                    continue
            if matches_line:
                return tag
            candidates.append(tag)
        return candidates[0] if len(candidates) == 1 else None


class ModuleAnalyzer:
    annotations: dict[tuple[str, str], str]
    attr_docs: dict[tuple[str, str], list[str]]
    finals: list[str]
    overloads: dict[str, list[Signature]]
    tagorder: dict[str, int]
    tags: dict[str, tuple[str, int, int]]

    # cache for analyzer objects -- caches both by module and file name
    cache: dict[tuple[Literal['file', 'module'], str | Path], Any] = {}

    @staticmethod
    def get_module_source(modname: str) -> tuple[_StrPath | None, str | None]:
        """Try to find the source code for a module.

        Returns ('filename', 'source'). One of it can be None if
        no filename or source found
        """
        try:
            mod = import_module(modname)
        except Exception as err:
            raise PycodeError('error importing %r' % modname, err) from err
        loader = getattr(mod, '__loader__', None)
        filename: str | None = getattr(mod, '__file__', None)
        if loader and getattr(loader, 'get_source', None):
            # prefer Native loader, as it respects #coding directive
            try:
                source = loader.get_source(modname)
                if source:
                    mod_path = None if filename is None else _StrPath(filename)
                    # no exception and not None - it must be module source
                    return mod_path, source
            except ImportError:
                pass  # Try other "source-mining" methods
        if filename is None and loader and getattr(loader, 'get_filename', None):
            # have loader, but no filename
            try:
                filename = loader.get_filename(modname)
            except ImportError as err:
                raise PycodeError(
                    'error getting filename for %r' % modname, err
                ) from err
        if filename is None:
            # all methods for getting filename failed, so raise...
            raise PycodeError('no source found for module %r' % modname)
        mod_path = _StrPath(filename).resolve()
        if mod_path.suffix in {'.pyo', '.pyc'}:
            mod_path_pyw = mod_path.with_suffix('.pyw')
            if not mod_path.is_file() and mod_path_pyw.is_file():
                mod_path = mod_path_pyw
            else:
                mod_path = mod_path.with_suffix('.py')
        elif mod_path.suffix not in {'.py', '.pyw'}:
            msg = f'source is not a .py file: {mod_path!r}'
            raise PycodeError(msg)

        if not mod_path.is_file():
            msg = f'source file is not present: {mod_path!r}'
            raise PycodeError(msg)
        return mod_path, None

    @classmethod
    def for_string(
        cls: type[ModuleAnalyzer],
        string: str,
        modname: str,
        srcname: str | os.PathLike[str] = '<string>',
    ) -> ModuleAnalyzer:
        return cls(string, modname, srcname)

    @classmethod
    def for_file(
        cls: type[ModuleAnalyzer], filename: str | os.PathLike[str], modname: str
    ) -> ModuleAnalyzer:
        filename = _StrPath(filename)
        if ('file', filename) in cls.cache:
            return cls.cache['file', filename]
        try:
            with tokenize.open(filename) as f:
                string = f.read()
            obj = cls(string, modname, filename)
            cls.cache['file', filename] = obj
        except Exception as err:
            raise PycodeError('error opening %r' % filename, err) from err
        return obj

    @classmethod
    def for_module(cls: type[ModuleAnalyzer], modname: str) -> ModuleAnalyzer:
        if ('module', modname) in cls.cache:
            entry = cls.cache['module', modname]
            if isinstance(entry, PycodeError):
                raise entry
            return entry

        try:
            filename, source = cls.get_module_source(modname)
            if source is not None:
                obj = cls.for_string(source, modname, filename or '<string>')
            elif filename is not None:
                obj = cls.for_file(filename, modname)
        except PycodeError as err:
            cls.cache['module', modname] = err
            raise
        cls.cache['module', modname] = obj
        return obj

    def __init__(
        self, source: str, modname: str, srcname: str | os.PathLike[str]
    ) -> None:
        self.modname = modname  # name of the module
        self.srcname = str(srcname)  # name of the source file

        # cache the source code as well
        self.code = source

        self._analyzed = False

    def analyze(self) -> None:
        """Analyze the source code."""
        if self._analyzed:
            return

        try:
            parser = Parser(self.code)
            parser.parse()

            self.attr_docs = {}
            for scope, comment in parser.comments.items():
                if comment:
                    self.attr_docs[scope] = [*comment.splitlines(), '']
                else:
                    self.attr_docs[scope] = ['']

            self.annotations = parser.annotations
            self.finals = parser.finals
            self.overloads = parser.overloads
            self.tags = parser.definitions
            self._definition_index = _DefinitionIndex.from_parser(parser)
            self.tagorder = parser.deforders
            self._analyzed = True
        except Exception as exc:
            msg = f'parsing {self.srcname!r} failed: {exc!r}'
            raise PycodeError(msg) from exc

    def find_attr_docs(self) -> dict[tuple[str, str], list[str]]:
        """Find class and module-level attributes and their documentation."""
        self.analyze()
        return self.attr_docs

    def find_tags(self) -> dict[str, tuple[str, int, int]]:
        """Find class, function and method definitions and their location."""
        self.analyze()
        return self.tags

    def _get_definition_index(self) -> _DefinitionIndex:
        self.analyze()
        return self._definition_index.copy()

    def find_definition(
        self,
        name: str,
        *,
        first_line: int | None = None,
        accessor: Literal['getter', 'setter', 'deleter'] | None = None,
    ) -> tuple[str, int, int] | None:
        """Find an occurrence of a definition, including property accessors.

        ``first_line`` identifies a definition by a line in its source range,
        including decorators. ``accessor`` selects a property accessor.
        If the line is absent or matches no compatible definition, return
        the only matching occurrence, or ``None`` if there is no unique match.
        Without either selector, return the same definition as :meth:`find_tags`.

        The result is a ``(kind, start, end)`` tuple with one-based, inclusive
        line numbers.
        """
        self.analyze()
        if first_line is None and accessor is None:
            return self.tags.get(name)
        return self._definition_index.find(
            name, first_line=first_line, accessor=accessor
        )


def _source_definitions(
    module: str,
    code: str,
    filename: str | os.PathLike[str] | None,
    *,
    previous: _DefinitionIndex | None = None,
) -> _DefinitionIndex:
    """Return an owned index without changing the shared analyzer cache.

    The caller may supply a previous index for the same source text.
    """
    if previous is not None and previous.version == _DEFINITION_INDEX_VERSION:
        return previous.copy()

    srcname = filename or '<string>'
    candidates = [ModuleAnalyzer.cache.get(('module', module))]
    if filename is not None:
        candidates.append(ModuleAnalyzer.cache.get(('file', _StrPath(filename))))
    for analyzer in candidates:
        if (
            type(analyzer) is ModuleAnalyzer
            and analyzer._analyzed
            and analyzer.code == code
            and analyzer.srcname == str(srcname)
            and analyzer._definition_index.version == _DEFINITION_INDEX_VERSION
        ):
            return analyzer._get_definition_index()

    # A fresh analyzer is local, so we can take ownership of its index.
    analyzer = ModuleAnalyzer.for_string(code, module, srcname)
    analyzer.analyze()
    return analyzer._definition_index
