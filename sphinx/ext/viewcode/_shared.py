"""Source requests, saved analysis and the current build state."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal, NamedTuple

from sphinx.errors import ExtensionError
from sphinx.locale import __

if TYPE_CHECKING:
    from pathlib import Path

    from sphinx.builders import Builder
    from sphinx.pycode import _DefinitionIndex


OUTPUT_DIRNAME = '_modules'
_OVERVIEW_PAGE = (PurePosixPath(OUTPUT_DIRNAME) / 'index').as_posix()
type SourceTag = tuple[Literal['class', 'def', 'other'], int, int]
type _Accessor = Literal['getter', 'setter', 'deleter']


class _Resolved(NamedTuple):
    """An implementation name, optional location hints and lookup dependencies."""

    module: str
    fullname: str | None
    first_line: int | None = None
    accessor: _Accessor | None = None
    dependencies: tuple[Path, ...] = ()
    kind: Literal['class', 'def'] | None = None
    provider_alias: str | None = None


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """Source text and tags owned by viewcode, with optional Python analysis."""

    code: str
    tags: dict[str, SourceTag]
    filename: Path | None
    lexer: str | None
    definitions: _DefinitionIndex | None = None


@lru_cache(maxsize=512)
def _module_page(module: str) -> str:
    """Validate a dotted module name and return its logical source page."""
    parts = module.split('.')
    if '' in parts or any(c in module for c in '/\\\x00'):
        raise ExtensionError(__('Invalid viewcode module name: %r') % module)
    return PurePosixPath(OUTPUT_DIRNAME, *parts).as_posix()


def _source_error(module: str, detail: str) -> ExtensionError:
    """Identify the module whose source data failed validation."""
    return ExtensionError(__('Invalid viewcode source for %r: %s') % (module, detail))


@dataclass
class _Page:
    """Selected source ranges and documentation targets for one module page."""

    snapshot: _Snapshot
    tags: dict[str, SourceTag] = field(default_factory=dict)
    backlinks: dict[str, tuple[str, str]] = field(default_factory=dict)


def is_supported_builder(builder: type[Builder], viewcode_enable_epub: bool) -> bool:
    """Check whether viewcode can publish source pages for this builder."""
    return (
        builder.format == 'html'
        and builder.name != 'singlehtml'
        and (not builder.name.startswith('epub') or viewcode_enable_epub)
    )
