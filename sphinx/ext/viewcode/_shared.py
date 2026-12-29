"""Output paths and supported builders for viewcode."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sphinx.builders import Builder


OUTPUT_DIRNAME = '_modules'


def is_supported_builder(builder: type[Builder], viewcode_enable_epub: bool) -> bool:
    """Check whether viewcode can publish source pages for this builder."""
    return (
        builder.format == 'html'
        and builder.name != 'singlehtml'
        and (not builder.name.startswith('epub') or viewcode_enable_epub)
    )
