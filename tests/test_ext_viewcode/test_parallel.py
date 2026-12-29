"""Document ownership, agreement and conflicts across reader batches."""

from __future__ import annotations

from copy import copy
from typing import TYPE_CHECKING

import pytest

from sphinx.ext.viewcode import _collect, _shared

if TYPE_CHECKING:
    from sphinx.testing.util import SphinxTestApp


pytestmark = pytest.mark.sphinx(testroot='ext-viewcode-rewrite')


@pytest.mark.parametrize('order', [('one', 'two'), ('two', 'one')])
def test_viewcode_merge_batch_ownership(
    app: SphinxTestApp, order: tuple[str, str]
) -> None:
    state = _shared._state(app.env)
    retained = _shared._Request('retained', 'f', 'retained.f', True)
    state.requests['untouched'] = {retained}
    snapshot = _shared._Snapshot('def f(): pass\n', {'f': ('def', 1, 1)}, None, None)
    for docname in order:
        other = copy(app.env)
        incoming = _shared._State()
        request = _shared._Request('shared', 'f', f'{docname}.f', True)
        incoming.requests = {docname: {request}, 'untouched': set()}
        incoming.bindings = {request.source_key: _shared._Resolved('shared', 'f')}
        incoming.fresh_bindings = {request.source_key}
        incoming.sources = {'shared': snapshot}
        incoming.fresh = {'shared'}
        other.__dict__['_viewcode_state'] = incoming
        _collect.env_merge_info(app, app.env, {docname}, other)
        _collect.env_merge_info(app, app.env, {docname}, other)
    assert state.requests['untouched'] == {retained}
    assert set(state.requests) == {'one', 'two', 'untouched'}
    assert state.sources['shared'] == snapshot
    # A worker that no longer has requests for this document must clear
    # the previous owner, even if the environment contains inherited data.
    empty = copy(app.env)
    empty.__dict__['_viewcode_state'] = _shared._State()
    _collect.env_merge_info(app, app.env, {'one'}, empty)
    assert 'one' not in state.requests
    assert state.requests['two']
    _collect.env_purge_doc(app, app.env, 'two')
    assert set(state.requests) == {'untouched'}
