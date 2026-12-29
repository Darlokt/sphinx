"""Source requests, saved analysis and the current build state."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal, NamedTuple

from sphinx.errors import ExtensionError
from sphinx.locale import __

if TYPE_CHECKING:
    from pathlib import Path

    from sphinx.application import Sphinx
    from sphinx.builders import Builder
    from sphinx.environment import BuildEnvironment
    from sphinx.ext.viewcode import SourceTag
    from sphinx.pycode import _DefinitionIndex


OUTPUT_DIRNAME = '_modules'
_OVERVIEW_PAGE = (PurePosixPath(OUTPUT_DIRNAME) / 'index').as_posix()
type _Accessor = Literal['getter', 'setter', 'deleter']
type _SourceKey = tuple[str, str | None, bool]
type _Reference = tuple[str, _Request]


class _Resolved(NamedTuple):
    """An implementation name, optional location hints and lookup dependencies."""

    module: str
    fullname: str | None
    first_line: int | None = None
    accessor: _Accessor | None = None
    dependencies: tuple[Path, ...] = ()
    kind: Literal['class', 'def'] | None = None
    provider_alias: str | None = None


class _Request(NamedTuple):
    """A source link and its optional, independently visible backlink target."""

    module: str
    fullname: str | None
    target_id: str | None
    explicit: bool = False
    conditions: tuple[str, ...] = ()
    target_conditions: tuple[str, ...] = ()

    @property
    def source_key(self) -> _SourceKey:
        """Identify requests that can share an implementation lookup."""
        return self.module, self.fullname, self.explicit


@dataclass(frozen=True, slots=True)
class _Snapshot:
    """Source text and tags owned by viewcode, with optional Python analysis."""

    code: str
    tags: dict[str, SourceTag]
    filename: Path | None
    lexer: str | None
    definitions: _DefinitionIndex | None = None


@dataclass
class _State:
    """Document requests and analysis merged from readers and saved between builds."""

    requests: dict[str, set[_Request]] = field(default_factory=dict)
    bindings: dict[_SourceKey, _Resolved | None] = field(default_factory=dict)
    sources: dict[str, _Snapshot | None] = field(default_factory=dict)
    # Serialized for worker merging, but reset at the beginning of every build.
    fresh_bindings: set[_SourceKey] = field(default_factory=set)
    fresh: set[str] = field(default_factory=set)


@dataclass
class _Page:
    """Selected source ranges and documentation targets for one module page."""

    snapshot: _Snapshot
    tags: dict[str, SourceTag] = field(default_factory=dict)
    backlinks: dict[str, tuple[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class _PublicationPlan:
    """Finalized pages and link destinations that writers treat as read-only."""

    pages: dict[str, _Page]
    links: dict[_Reference, tuple[str, str]]


@dataclass
class _Run:
    """Bookkeeping for one build.

    Forked readers start fresh. Writers inherit the finalized plan.
    """

    process_id: int = field(default_factory=os.getpid)
    pending_rereads: set[str] = field(default_factory=set)
    paths: dict[str, Path] = field(default_factory=dict)
    conflicts: set[str] = field(default_factory=set)
    binding_conflicts: set[_SourceKey] = field(default_factory=set)
    plan: _PublicationPlan | None = None
    previous_owners: set[str] = field(default_factory=set)
    pending_link_signatures: dict[str, str] | None = None
    highlight_keys: set[str] = field(default_factory=set)
    collected: bool = False


def _state(env: BuildEnvironment) -> _State:
    """Get or initialize the viewcode data saved in the build environment."""
    state: _State | None = getattr(env, '_viewcode_state', None)
    if state is None:
        state = _State()
        env.__dict__['_viewcode_state'] = state
    return state


def _run(app: Sphinx) -> _Run:
    """Initialize process-local state before checking cached bindings or snapshots."""
    run: _Run | None = getattr(app, '_viewcode_run', None)
    pid = os.getpid()
    if run is not None:
        if run.process_id == pid:
            return run
        if run.plan is not None:
            run.process_id = pid
            return run

        # A forked reader may inherit results merged from an earlier batch.
        state = _state(app.env)
        state.fresh.clear()
        state.fresh_bindings.clear()

    run = _Run(process_id=pid)
    app.__dict__['_viewcode_run'] = run
    return run


@lru_cache(maxsize=512)
def _module_page(module: str) -> str:
    """Validate a dotted module name and return its logical source page."""
    parts = module.split('.')
    if '' in parts or any(c in module for c in '/\\\x00'):
        raise ExtensionError(__('Invalid viewcode module name: %r') % module)
    return PurePosixPath(OUTPUT_DIRNAME, *parts).as_posix()


def _plain_string(value: str) -> str:
    """Copy the underlying text without invoking an overridden __str__ method."""
    return str.__str__(value)  # ruff: ignore[unnecessary-dunder-call]


def _source_error(module: str, detail: str) -> ExtensionError:
    """Identify the module whose source data failed validation."""
    return ExtensionError(__('Invalid viewcode source for %r: %s') % (module, detail))


def is_supported_builder(builder: type[Builder], viewcode_enable_epub: bool) -> bool:
    """Check whether viewcode can publish source pages for this builder."""
    return (
        builder.format == 'html'
        and builder.name != 'singlehtml'
        and (not builder.name.startswith('epub') or viewcode_enable_epub)
    )
