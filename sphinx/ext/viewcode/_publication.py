"""Select visible source occurrences, validate ranges and choose backlinks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sphinx.ext.viewcode._shared import SourceTag, _source_error
from sphinx.locale import __

if TYPE_CHECKING:
    from collections.abc import Mapping

type _Definition = tuple[str, SourceTag]


def _source_line_count(code: str) -> int:
    """Count physical lines after normalizing CRLF and CR line endings."""
    # Pygments normalizes CRLF and CR. Other separators, such as a form
    # feed in a comment, are part of the line and must survive decoration.
    code = code.replace('\r\n', '\n').replace('\r', '\n')
    return code.removesuffix('\n').count('\n') + 1


def _validated_ranges(
    module: str, code: str, tags: Mapping[str, SourceTag]
) -> dict[str, SourceTag]:
    """Clip selected ranges to the file and order enclosing blocks before children."""
    line_count = _source_line_count(code)
    ranges: dict[str, SourceTag] = {}
    stack: list[int] = []

    def source_order(item: _Definition) -> tuple[int, int, str]:
        """Open enclosing ranges first when several start on the same line."""
        name, (_, start, end) = item
        return start, -min(end, line_count), name

    for name, tag in sorted(tags.items(), key=source_order):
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
