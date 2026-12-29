"""Source requests, saved analysis and the current build state."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, NamedTuple

if TYPE_CHECKING:
    from pathlib import Path

    from sphinx.builders import Builder


OUTPUT_DIRNAME = '_modules'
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


def is_supported_builder(builder: type[Builder], viewcode_enable_epub: bool) -> bool:
    """Check whether viewcode can publish source pages for this builder."""
    return (
        builder.format == 'html'
        and builder.name != 'singlehtml'
        and (not builder.name.startswith('epub') or viewcode_enable_epub)
    )
